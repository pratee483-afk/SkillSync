
from app import get_db_connection
from werkzeug.security import generate_password_hash
from getpass import getpass

name = input("Enter admin name: ").strip()
email = input("Enter admin email: ").strip().lower()
password = getpass("Create admin password: ")
confirm_password = getpass("Confirm admin password: ")

if not name or not email or not password:
    print("All fields are required.")
    raise SystemExit

if password != confirm_password:
    print("Passwords do not match.")
    raise SystemExit

if len(password) < 8:
    print("Password must contain at least 8 characters.")
    raise SystemExit

db = None
cursor = None

try:
    db = get_db_connection()
    cursor = db.cursor()

    password_hash = generate_password_hash(password)

    cursor.execute("""
        INSERT INTO admin_users (name, email, password_hash)
        VALUES (%s, %s, %s)
    """, (name, email, password_hash))

    db.commit()
    print("Admin account created successfully!")

except Exception as error:
    if db:
        db.rollback()
    print("Admin creation error:", error)

finally:
    if cursor:
        cursor.close()
    if db and db.is_connected():
        db.close()
