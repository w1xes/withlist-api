import logging
import os

from dotenv import load_dotenv
from fastapi import FastAPI, Depends, HTTPException, Response, status
from fastapi.security import OAuth2PasswordBearer, OAuth2PasswordRequestForm
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session
from datetime import datetime, timedelta
from typing import List
import json

from cache import Cache
from database import get_db, health_engine
from models import User, WishList, WishItem
from schemas import (
    UserCreate, UserResponse, Token, WishListCreate, WishListResponse,
    WishItemCreate, WishItemResponse, WishItemStatusResponse
)
from auth import ACCESS_TOKEN_EXPIRE_MINUTES, authenticate_user, create_access_token, get_current_user
from crud import (
    create_user, get_user_by_email, create_wishlist, get_wishlists,
    get_wishlist_by_id, add_wish_item, get_wish_items, mark_item_status,
    get_item_statuses
)

# The schema is created and changed only by "alembic upgrade head", never at application startup.

logger = logging.getLogger(__name__)

app = FastAPI(title="Wish List API", version="1.0.0")

# app.add_middleware(
#     CORSMiddleware,
#     allow_origins=["*"],
#     allow_credentials=True,
#     allow_methods=["*"],
#     allow_headers=["*"],
# )


load_dotenv(override=False)

ENVIRONMENT = os.getenv("ENVIRONMENT", "development")
ALLOWED_ORIGINS = os.getenv("ALLOWED_ORIGINS", "http://localhost:5173")


def parse_origins(value: str) -> list[str]:
    """Comma separated origins. Spaces, a trailing slash and empty entries are dropped,
    because the browser sends an origin without them and CORS compares exact strings."""
    origins = (origin.strip().rstrip("/") for origin in value.split(","))
    return [origin for origin in origins if origin]


origins = parse_origins(ALLOWED_ORIGINS)

app.add_middleware(
    CORSMiddleware,
    allow_origins=origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

REDIS_URL = os.getenv("REDIS_URL") or "redis://localhost:6379"
# With a rediss:// URL the server certificate is verified. REDIS_CA_CERT is only needed when
# the provider signs it with its own certificate authority.
cache = Cache(REDIS_URL, ca_cert=os.getenv("REDIS_CA_CERT"))

# The endpoints are plain functions: the database and Redis clients are synchronous, so FastAPI
# runs them in worker threads and a slow call does not block the other requests.

oauth2_scheme = OAuth2PasswordBearer(tokenUrl="token")


@app.post("/register", response_model=UserResponse)
def register(user: UserCreate, db: Session = Depends(get_db)):
    already_registered = HTTPException(status_code=400, detail="Email already registered")
    if get_user_by_email(db, email=user.email):
        raise already_registered
    try:
        return create_user(db=db, user=user)
    except IntegrityError:
        # A parallel request with the same e-mail passed the check above and committed first.
        db.rollback()
        if get_user_by_email(db, email=user.email) is None:
            raise
        raise already_registered


@app.post("/token", response_model=Token)
def login(form_data: OAuth2PasswordRequestForm = Depends(), db: Session = Depends(get_db)):
    user = authenticate_user(db, form_data.username, form_data.password)
    if not user:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Incorrect email or password",
            headers={"WWW-Authenticate": "Bearer"},
        )
    access_token_expires = timedelta(minutes=ACCESS_TOKEN_EXPIRE_MINUTES)
    access_token = create_access_token(
        data={"sub": user.email}, expires_delta=access_token_expires
    )
    return {"access_token": access_token, "token_type": "bearer"}


@app.get("/users/me", response_model=UserResponse)
def read_users_me(current_user: User = Depends(get_current_user)):
    return current_user


@app.post("/wishlists", response_model=WishListResponse)
def create_new_wishlist(
        wishlist: WishListCreate,
        current_user: User = Depends(get_current_user),
        db: Session = Depends(get_db)
):
    new_wishlist = create_wishlist(db=db, wishlist=wishlist, user_id=current_user.id)

    cache.delete("all_wishlists", f"user_{current_user.id}_wishlists")

    return new_wishlist


@app.get("/wishlists", response_model=List[WishListResponse])
def get_all_wishlists(db: Session = Depends(get_db)):
    cached_wishlists, generation = cache.get("all_wishlists")
    if cached_wishlists:
        return json.loads(cached_wishlists)

    wishlists = get_wishlists(db)

    cache.setex("all_wishlists", 300, json.dumps(
        [wishlist.to_dict() for wishlist in wishlists]
    ), generation)

    return wishlists


@app.get("/my-wishlists", response_model=List[WishListResponse])
def get_my_wishlists(
        db: Session = Depends(get_db),
        current_user: User = Depends(get_current_user)
):
    cached, generation = cache.get(f"user_{current_user.id}_wishlists")
    if cached:
        return json.loads(cached)
    wishlists = db.query(WishList).filter(WishList.user_id == current_user.id).all()
    cache.setex(f"user_{current_user.id}_wishlists", 300,
                json.dumps([wishlist.to_dict() for wishlist in wishlists]), generation)

    return wishlists


@app.get("/wishlists/{wishlist_id}", response_model=WishListResponse)
def get_wishlist(wishlist_id: int, db: Session = Depends(get_db)):
    wishlist = get_wishlist_by_id(db, wishlist_id)
    if wishlist is None:
        raise HTTPException(status_code=404, detail="Wishlist not found")
    return wishlist


@app.post("/wishlists/{wishlist_id}/items", response_model=WishItemResponse)
def add_item_to_wishlist(
        wishlist_id: int,
        item: WishItemCreate,
        current_user: User = Depends(get_current_user),
        db: Session = Depends(get_db)
):
    wishlist = get_wishlist_by_id(db, wishlist_id)
    if wishlist is None:
        raise HTTPException(status_code=404, detail="Wishlist not found")

    if wishlist.user_id != current_user.id:
        raise HTTPException(status_code=403, detail="Not enough permissions")

    new_item = add_wish_item(db=db, item=item, wishlist_id=wishlist_id)

    cache.delete(f"wishlist_items_{wishlist_id}", "all_wishlists", f"user_{current_user.id}_wishlists")

    return new_item


@app.delete("/wishlists/{wishlist_id}/items/{item_id}", response_model=WishItemResponse)
def delete_item_from_wishlist(
        wishlist_id: int,
        item_id: int,
        current_user: User = Depends(get_current_user),
        db: Session = Depends(get_db)
):
    wishlist = db.query(WishList).filter(WishList.id == wishlist_id).first()
    if wishlist is None:
        raise HTTPException(status_code=404, detail="Wishlist not found")

    if wishlist.user_id != current_user.id:
        raise HTTPException(status_code=403, detail="Not enough permissions")

    # The row stays locked until the commit: a parallel delete or mark of this item waits here.
    item = db.query(WishItem).filter(
        WishItem.id == item_id,
        WishItem.wishlist_id == wishlist_id
    ).with_for_update().first()
    if item is None:
        raise HTTPException(status_code=404, detail="Item not found")

    db.delete(item)
    db.commit()

    cache.delete(f"wishlist_items_{wishlist_id}", f"item_statuses_{item_id}",
                 "all_wishlists", f"user_{current_user.id}_wishlists")

    return item


@app.get("/wishlists/{wishlist_id}/items", response_model=List[WishItemResponse])
def get_wishlist_items(wishlist_id: int, db: Session = Depends(get_db)):
    cached_items, generation = cache.get(f"wishlist_items_{wishlist_id}")
    if cached_items:
        return json.loads(cached_items)

    items = get_wish_items(db, wishlist_id)

    cache.setex(f"wishlist_items_{wishlist_id}", 180, json.dumps(
        [item.to_dict() for item in items]
    ), generation)

    return items


@app.post("/wishlists/{wishlist_id}/items/{item_id}/mark")
def mark_item(
        wishlist_id: int,
        item_id: int,
        current_user: User = Depends(get_current_user),
        db: Session = Depends(get_db)
):
    wishlist = get_wishlist_by_id(db, wishlist_id)
    if wishlist is None:
        raise HTTPException(status_code=404, detail="Wishlist not found")

    items = get_wish_items(db, wishlist_id)
    item_exists = any(item.id == item_id for item in items)
    if not item_exists:
        raise HTTPException(status_code=404, detail="Item not found")

    status_record = mark_item_status(
        db=db,
        item_id=item_id,
        user_id=current_user.id
    )
    if status_record is None:
        raise HTTPException(status_code=404, detail="Item not found")

    cache.delete(f"wishlist_items_{wishlist_id}", f"item_statuses_{item_id}")

    return {"message": "Item status updated", "marked": status_record.marked}


@app.get("/wishlists/{wishlist_id}/items/{item_id}/statuses", response_model=List[WishItemStatusResponse])
def get_item_status_history(
        wishlist_id: int,
        item_id: int,
        current_user: User = Depends(get_current_user),
        db: Session = Depends(get_db)
):
    wishlist = get_wishlist_by_id(db, wishlist_id)
    if wishlist is None:
        raise HTTPException(status_code=404, detail="Wishlist not found")

    if wishlist.user_id != current_user.id:
        raise HTTPException(status_code=403, detail="Not enough permissions")

    cached_statuses, generation = cache.get(f"item_statuses_{item_id}")
    if cached_statuses:
        return json.loads(cached_statuses)

    statuses = get_item_statuses(db, item_id)
    serialized_statuses = [status.to_dict() for status in statuses]

    cache.setex(f"item_statuses_{item_id}", 120, json.dumps(serialized_statuses), generation)

    return serialized_statuses


@app.get("/health")
def health_check(response: Response):
    # Every endpoint needs the database, so without it the instance is unhealthy (503) and the
    # platform does not switch traffic to a new deploy with a wrong database configuration.
    # health_engine has its own connection: a busy application pool does not make this check fail.
    try:
        with health_engine.connect() as connection:
            connection.execute(text("SELECT 1"))
        database_status = "healthy"
    except SQLAlchemyError as error:
        logger.warning("Database health check failed: %s", type(error).__name__)
        database_status = "unhealthy"
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE

    # Redis is only a cache: it is reported, but it does not affect the result.
    redis_status = "healthy" if cache.ping() else "unhealthy"

    return {
        "status": database_status,
        "database": database_status,
        "redis": redis_status,
        "timestamp": datetime.utcnow()
    }


@app.get("/version")
def version():
    # GIT_SHA is set in the image at build time.
    return {"sha": os.getenv("GIT_SHA") or "unknown"}


if __name__ == "__main__":
    import serve

    serve.main()
