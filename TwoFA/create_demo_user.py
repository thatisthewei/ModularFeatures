import getpass
import sqlite3

from auth import hash_password
from database import init_db, create_user


def main():
    """ Create a local demo user. """
    init_db()

    email = input("Enter your email address: ").strip().lower()

    if not email or "@" not in email:
        print("Please enter a valid test email address.")
        return

    password = getpass.getpass("Enter the password for the email.\n The password must be between 10 and 20 characters long: ")
    confirmation = getpass.getpass("Confirm your password: ")

    if password != confirmation:
        print("Passwords do not match.")
        return

    if not 10 <= len(password) <= 20:
        print("Password must be between 10 and 20 characters long.")
        return

    password_hash = hash_password(password)

    try:
        create_user(email, password_hash)
    except sqlite3.IntegrityError:
        print("Could not create user. The account may already exist.")
        return


if __name__ == "__main__":
    main()