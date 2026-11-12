"""
One-off reset + seed script for the trimmed billing/check-in schema.

1. Creates all tables (SQLAlchemy ``create_all`` — safe to run repeatedly).
2. Wipes existing check-in/customer/kid/invoice rows (old demo/test data).
3. Reseeds one Super Admin, one Manager, one Staff account, a default
   SystemConfig row, and a handful of dummy parent/kid records.

Run once from the project root: python scripts/reset_and_seed.py
"""
import sys
from pathlib import Path

from werkzeug.security import generate_password_hash

# Allow running as a plain script from the project root.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import create_app
from app.extensions import db
from app.models import AdminUser, CheckinSession, Child, Customer, Invoice
from app.services.defaults import get_or_create_system_config

SEED_ACCOUNTS = [
    ("Super Admin", "superadmin@funkeymonkey.in", "Monkey@2026", "super_admin"),
    ("Manager", "manager@funkeymonkey.in", "Monkey@2026", "manager"),
    ("Staff", "staff@funkeymonkey.in", "Monkey@2026", "staff"),
]

DUMMY_FAMILIES = [
    # (parent name, phone, [ (kid name, age, gender) ])
    ("Priya Sharma", "9822011111", [("Vivaan Sharma", 6, "Male")]),
    ("Rahul Patel", "9822022222", [("Aarav Patel", 8, "Male"), ("Ira Patel", 4, "Female")]),
    ("Sneha Deshmukh", "9822033333", [("Myra Deshmukh", 7, "Female")]),
    ("Amit Kulkarni", "9822044444", [("Advik Kulkarni", 9, "Male")]),
    ("Neha Joshi", "9822055555", [("Anaya Joshi", 3, "Female"), ("Reyansh Joshi", 10, "Male")]),
]


def wipe_data():
    Invoice.query.delete()
    CheckinSession.query.delete()
    Child.query.delete()
    Customer.query.delete()
    AdminUser.query.delete()
    db.session.commit()
    print("[wipe] Cleared admin_users, customers, children, and dependent tables.")


def seed_accounts():
    for name, email, password, role in SEED_ACCOUNTS:
        db.session.add(AdminUser(
            email=email, password_hash=generate_password_hash(password),
            name=name, role=role, active=True,
        ))
    db.session.commit()
    print(f"[seed] Created {len(SEED_ACCOUNTS)} admin accounts.")


def seed_dummy_families():
    for parent_name, phone, kids in DUMMY_FAMILIES:
        customer = Customer(name=parent_name, phone=phone)
        db.session.add(customer)
        db.session.flush()
        for kid_name, age, gender in kids:
            db.session.add(Child(parent_id=customer.id, name=kid_name, age=age, gender=gender))
    db.session.commit()
    print(f"[seed] Created {len(DUMMY_FAMILIES)} dummy families with their kids.")


def main():
    app = create_app()
    with app.app_context():
        db.create_all()
        wipe_data()
        seed_accounts()
        seed_dummy_families()
        get_or_create_system_config()
        print("[done] Reset and reseed complete.")


if __name__ == "__main__":
    main()
