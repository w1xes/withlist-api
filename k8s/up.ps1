# Creates the cluster (if it does not exist) and deploys the whole application.
# Run from anywhere: .\k8s\up.ps1   (Windows PowerShell 5.1 or PowerShell 7)
$ErrorActionPreference = 'Stop'

$cluster = 'wishlist'
$namespace = 'wishlist'
$started = Get-Date

# Every command names the context, so nothing is ever applied to another cluster.
function Invoke-Kubectl {
    & kubectl --context "k3d-$cluster" @args
    if ($LASTEXITCODE -ne 0) { throw "kubectl exited with code $LASTEXITCODE" }
}

function Invoke-K3d {
    & k3d @args
    if ($LASTEXITCODE -ne 0) { throw "k3d exited with code $LASTEXITCODE" }
}

function New-RandomHex {
    $bytes = New-Object byte[] 32
    [System.Security.Cryptography.RandomNumberGenerator]::Create().GetBytes($bytes)
    -join ($bytes | ForEach-Object { $_.ToString('x2') })
}

# 1. Cluster
$existing = (Invoke-K3d cluster list -o json | ConvertFrom-Json) | Where-Object { $_.name -eq $cluster }
if ($existing) {
    Invoke-K3d cluster start $cluster
} else {
    Invoke-K3d cluster create --config (Join-Path $PSScriptRoot 'cluster.yaml')
}

# Traefik is installed by k3s in the background and may not exist yet.
$deadline = (Get-Date).AddMinutes(5)
while (-not (Invoke-Kubectl -n kube-system get deployment traefik --ignore-not-found -o name)) {
    if ((Get-Date) -gt $deadline) { throw 'Traefik did not appear in 5 minutes' }
    Start-Sleep -Seconds 3
}
Invoke-Kubectl -n kube-system rollout status deployment/traefik --timeout=300s

# 2. Namespace and Secret. The passwords are generated here and exist only in the cluster.
Invoke-Kubectl apply -f (Join-Path $PSScriptRoot 'namespace.yaml')
if (-not (Invoke-Kubectl -n $namespace get secret wishlist-secrets --ignore-not-found -o name)) {
    Invoke-Kubectl -n $namespace create secret generic wishlist-secrets `
        "--from-literal=DB_PASSWORD=$(New-RandomHex)" "--from-literal=SECRET_KEY=$(New-RandomHex)"
    Invoke-Kubectl -n $namespace label secret wishlist-secrets app=wishlist component=config
}

# 3. Database and cache
Invoke-Kubectl apply -k $PSScriptRoot -l 'component in (config,db,cache)'
Invoke-Kubectl -n $namespace rollout status statefulset/postgres --timeout=300s

# 4. Migrations. The API is updated only after the Job succeeds; if it fails, the script stops here
# and the old API pods keep running.
$job = Invoke-Kubectl apply -k $PSScriptRoot -l component=migrate --dry-run=client -o name
# A finished Job cannot be changed or restarted, so an earlier one for the same image is removed.
# Running the migrations again is harmless: they only go up to the head revision.
Invoke-Kubectl -n $namespace delete $job --ignore-not-found
Invoke-Kubectl apply -k $PSScriptRoot -l component=migrate
$deadline = (Get-Date).AddMinutes(6)
while ($true) {
    $done = "$(Invoke-Kubectl -n $namespace get $job -o "jsonpath={.status.conditions[?(@.status=='True')].type}")"
    if ($done -match 'Complete') { break }
    if ($done -match 'Failed' -or (Get-Date) -gt $deadline) {
        # Without the exit code check: there may be no pod left to read.
        & kubectl --context "k3d-$cluster" -n $namespace logs $job --tail=50
        throw "Migration $job did not succeed, the API was not updated"
    }
    Start-Sleep -Seconds 3
}

# 5. The rest of the application
Invoke-Kubectl apply -k $PSScriptRoot
foreach ($workload in 'deployment/redis', 'deployment/api', 'deployment/ui') {
    Invoke-Kubectl -n $namespace rollout status $workload --timeout=300s
}

Invoke-Kubectl -n $namespace get 'pods,svc,ingress'
"Ready in {0:N0} s: http://wishlist.localhost:8080 and http://api.wishlist.localhost:8080" -f ((Get-Date) - $started).TotalSeconds
