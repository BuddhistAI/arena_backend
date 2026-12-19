import json
import jwt
import requests
from typing import Optional, Dict, Any
from fastapi import Depends, HTTPException, status, Request
from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials
from sqlalchemy.orm import Session
from database import get_db
from models.user import ADMIN_ROLE, User
import os
from functools import lru_cache
from sqlalchemy.exc import IntegrityError

# Auth0 configuration
AUTH0_DOMAIN = os.getenv("AUTH0_DOMAIN")
AUTH0_AUDIENCE = os.getenv("AUTH0_AUDIENCE")  # Changed from AUTH0_API_AUDIENCE to match Node.js
AUTH0_ALGORITHMS = ["RS256"]

security = HTTPBearer()


class Auth0JWKSError(Exception):
    """Exception raised for Auth0 JWKS errors."""
    pass


class Auth0TokenError(Exception):
    """Exception raised for Auth0 token errors."""
    pass


@lru_cache()
def get_auth0_public_key():
    """Get Auth0 public key for JWT verification."""
    if not AUTH0_DOMAIN:
        raise Auth0JWKSError("AUTH0_DOMAIN not configured")
    
    jwks_url = f"https://{AUTH0_DOMAIN}/.well-known/jwks.json"
    try:
        response = requests.get(jwks_url, timeout=10)
        response.raise_for_status()
        return response.json()
    except requests.RequestException as e:
        raise Auth0JWKSError(f"Failed to fetch JWKS: {e}")


def get_signing_key(token: str) -> str:
    """Get the signing key for token verification."""
    try:
        # Get the token header
        unverified_header = jwt.get_unverified_header(token)
        
        # Get Auth0 public keys
        jwks = get_auth0_public_key()
        
        # Find the correct key
        rsa_key = None
        for key in jwks["keys"]:
            if key["kid"] == unverified_header["kid"]:
                rsa_key = {
                    "kty": key["kty"],
                    "kid": key["kid"],
                    "use": key["use"],
                    "n": key["n"],
                    "e": key["e"]
                }
                break
        
        if not rsa_key:
            raise Auth0TokenError("Unable to find appropriate key")
        
        # Construct the key using PyJWT's RSAAlgorithm
        from jwt.algorithms import RSAAlgorithm
        public_key = RSAAlgorithm.from_jwk(json.dumps(rsa_key))
        return public_key
        
    except Exception as e:
        raise Auth0TokenError(f"Failed to get signing key: {str(e)}")


def auth0_verify_token(token: str) -> Dict[str, Any]:
    """Verify Auth0 JWT token and return payload - matches Node.js auth0VerifyToken function."""
    if not AUTH0_DOMAIN or not AUTH0_AUDIENCE:
        raise Auth0TokenError("Auth0 configuration missing")
    
    try:
        # Get signing key
        public_key = get_signing_key(token)
        
        # Verify and decode the token
        payload = jwt.decode(
            token,
            public_key,
            algorithms=AUTH0_ALGORITHMS,
            audience=AUTH0_AUDIENCE,
            issuer=f"https://{AUTH0_DOMAIN}/"
        )
        
        return payload
        
    except jwt.ExpiredSignatureError:
        raise Auth0TokenError("Token has expired")
    except jwt.InvalidTokenError as e:
        raise Auth0TokenError(f"Invalid token: {str(e)}")
    except Exception as e:
        raise Auth0TokenError(f"Token verification failed: {str(e)}")


def get_or_create_user_from_token(db: Session, token_payload: Dict[str, Any]) -> User:
    """Get or create user from Auth0 token payload - matches Node.js authenticate middleware logic."""
    
    # Extract user ID from 'sub' claim (same as Node.js)
    user_id = token_payload.get("sub")
    if not user_id:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="User ID claim missing from token"
        )
    
    # Try to find existing user by Auth0 ID
    user = db.query(User).filter(User.id == user_id).first()
    
    if not user:
        # Extract custom claims (same as Node.js)
        user_email = token_payload.get("https://pecha-tool/email")
        picture = token_payload.get("https://pecha-tool/picture")
        
        if not user_email or not picture:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Email or picture claim missing from token"
            )
        
        # Create username from email (same as Node.js: email.split("@")[0])
        username = user_email.split("@")[0]
        
        # Create new user (matching Node.js logic)
        user = User(
            id=user_id,
            username=username,
            first_name="",  # Default empty string for required field
            last_name="",   # Default empty string for required field
            email=user_email,
            role='user',  # Default role
            picture=picture  # Store picture URL
        )
        
        db.add(user)
        try:
            db.commit()
        except IntegrityError:
            # Undo the failed insert so this request's session stays usable.
            db.rollback()
            # Two first requests from a new login race to create the account:
            # the other one won, so use its row.
            existing = db.query(User).filter(User.id == user_id).first()
            if existing:
                return existing
            # The email belongs to an account that signs in with another
            # login method (a password, say, and now Google). Linking the two
            # is a staff decision, not something a token may do.
            print(f"❌ Sign-in refused: {user_id} uses an email registered to another login")
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="This email already has an account that signs in another way. "
                       "Sign in the way you did before, or ask staff to link the two.",
            ) from None
        db.refresh(user)

        print(f"✅ Created new user: {username}")
    
    return user


def authenticate(
    credentials: HTTPAuthorizationCredentials = Depends(security),
    db: Session = Depends(get_db)
) -> User:
    """
    FastAPI middleware that authenticates requests using Auth0 access tokens.
    This matches the Node.js authenticate function exactly.
    """
    if not credentials:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authorization header missing"
        )
    
    access_token = credentials.credentials
    
    try:
        # Verify the token with Auth0 (same as Node.js validateAuth0Token + auth0VerifyToken)
        token_payload = auth0_verify_token(access_token)
        
        # Get or create user from token payload (same as Node.js logic)
        user = get_or_create_user_from_token(db, token_payload)
        if user.role == "blocked":
            raise HTTPException(403, "This account is blocked. Contact staff for help.")
        return user
        
    except HTTPException:
        raise
    except Auth0TokenError as e:
        print(f"❌ Authentication error: {str(e)}")
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication failed"
        )
    except Exception as e:
        print(f"❌ Unexpected authentication error: {str(e)}")
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication failed"
        )


def get_optional_user(
    credentials: Optional[HTTPAuthorizationCredentials] = Depends(HTTPBearer(auto_error=False)),
    db: Session = Depends(get_db),
) -> Optional[User]:
    """For endpoints anyone may call that show more to some users (a FastAPI
    dependency). A token that does not verify still answers 401.

    Args:
        credentials: The request's bearer token, if it has one.
        db: Database session.

    Returns:
        The signed-in user, or None when the request has no bearer token.
    """
    if credentials is None:
        return None
    return authenticate(credentials, db)


# Alias for backward compatibility with existing code
get_current_user = authenticate
get_current_active_user = authenticate


def require_role(required_roles: list[str]):
    """A dependency that returns the signed-in user, or answers 403 when the
    user's role is not one of ``required_roles``. Roles are plain strings."""
    def role_checker(current_user: User = Depends(authenticate)) -> User:
        if current_user.role not in required_roles:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"Not allowed: this action requires the {' or '.join(required_roles)} role.",
            )
        return current_user
    return role_checker


# Admin means the user's role is ADMIN_ROLE. Use as ``Depends(require_admin)``.
require_admin = require_role([ADMIN_ROLE])


def require_signed_in_admin(user: Optional[User] = Depends(get_optional_user)) -> User:
    """The signed-in admin (a FastAPI dependency): 401 without a token, 403
    for anyone else. The Arena's admin routes use it; ``require_admin``
    answers 403 even without a token."""
    if user is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, detail="Not authenticated")
    if user.role != ADMIN_ROLE:
        raise HTTPException(
            status.HTTP_403_FORBIDDEN, detail="Not allowed: this action requires the admin role."
        )
    return user




def get_auth0_debug_info(access_token: str) -> Dict[str, Any]:
    """Get debug information about Auth0 token (for development only)."""
    try:
        token_payload = auth0_verify_token(access_token)
        
        return {
            "token_valid": True,
            "token_payload": token_payload,
            "auth0_domain": AUTH0_DOMAIN,
            "auth0_audience": AUTH0_AUDIENCE,
            "custom_claims": {
                "email": token_payload.get("https://pecha-tool/email"),
                "picture": token_payload.get("https://pecha-tool/picture"),
                "user_id": token_payload.get("sub")
            }
        }
    except Exception as e:
        return {
            "token_valid": False,
            "error": str(e),
            "auth0_domain": AUTH0_DOMAIN,
            "auth0_audience": AUTH0_AUDIENCE
        } 