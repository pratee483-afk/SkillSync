
from app import get_db_connection
from werkzeug.security import generate_password_hash
from getpass import getpass

current_email = input("Enter your current admin email: ").strip().lower()
new_email = input("Enter your new admin email: ").strip().lower()
new_password = getpass("Enter your new admin password: ")
confirm_password = getpass("Confirm your new password: ")

if not current_email or not new_email or not new_password:
    print("All fields are required.")
    raise SystemExit

if new_password != confirm_password:
    print("Passwords do not match.")
    raise SystemExit

if len(new_password) < 8:
    print("Password must contain at least 8 characters.")
    raise SystemExit

db = None
cursor = None

try:
    db = get_db_connection()
    cursor = db.cursor()

    password_hash = generate_password_hash(new_password)

    cursor.execute("""
        UPDATE admin_users
        SET email = %s, password_hash = %s
        WHERE email = %s
    """, (new_email, password_hash, current_email))

    if cursor.rowcount == 1:
        db.commit()
        print("Admin email and password updated successfully!")
    else:
        db.rollback()
        print("Current admin email not found.")

except Exception as error:
    if db:
        db.rollback()
    print("Error:", error)

finally:
    if cursor:
        cursor.close()
    if db and db.is_connected():
        db.close()
