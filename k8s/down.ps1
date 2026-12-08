# Deletes the cluster together with the database volume and the Secret.
$ErrorActionPreference = 'Stop'

& k3d cluster delete wishlist
if ($LASTEXITCODE -ne 0) { throw "k3d exited with code $LASTEXITCODE" }
