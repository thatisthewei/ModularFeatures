from argon2 import PasswordHasher, exceptions

from database import get_user_by_email


password_hasher = PasswordHasher()

# Used to perform a comparable password verification
# when no mathing user exists
DUMMY_HASH = password_hasher.hash("dummy-password-for-timing")


def hash_password(password: str) -> str:
    """ Hash a password using Argon2id. """
    return password_hasher.hash(password)


def verify_password(password: str, password_hash: str) -> bool:
    """ Verify a password against its stored hash."""

    try:
        return password_hasher.verify(password_hash, password)
    except exceptions.VerifyMismatchError:
        return False


def authenticate_user(email: str, password: str):
    """ Return the user if the credentials are correct. """
    normalized_email = email.strip().lower()

    user = get_user_by_email(normalized_email)

    stored_hash = user["password_hash"] if user else DUMMY_HASH

    try:
        is_valid = verify_password(password, stored_hash)
    except (exceptions.VerificationError, exceptions.InvalidHashError):
        # Malformed hashes indicate a data integrity problem
        raise RuntimeError("Password verification unavailable.") from None

    if not user or not user["is_active"] or not is_valid:
        return None

    return user