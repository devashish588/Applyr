"""Give an email account a new password (Applyr sends no reset emails).

    python scripts/reset_password.py person@example.com
"""
import getpass
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import db.db_client  # noqa: E402,F401  loads .env
from core.services import auth_service  # noqa: E402

if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    try:
        found = auth_service.set_password(sys.argv[1], getpass.getpass("New password: "))
    except auth_service.SignInError as e:
        sys.exit(str(e))
    print("Password changed." if found else "No email account has that address.")
