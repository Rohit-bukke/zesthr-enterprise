import os
import shutil
from pathlib import Path
import django
from django.core.wsgi import get_wsgi_application
from django.core.management import call_command

os.environ.setdefault(
    "DJANGO_SETTINGS_MODULE",
    os.environ.get("DJANGO_SETTINGS_MODULE", "payroll_project.settings.development"),
)

# Initialize Django BEFORE running any management commands or DB checks.
app = get_wsgi_application()

# In Vercel serverless environment without external DB, ensure /tmp/db.sqlite3 is migrated.
if os.environ.get("VERCEL") and not os.environ.get("DATABASE_URL", "").strip():
    tmp_db = Path("/tmp/db.sqlite3")
    base_dir = Path(__file__).resolve().parent
    local_db = base_dir / "db.sqlite3"

    if (not tmp_db.exists() or tmp_db.stat().st_size == 0) and local_db.exists():
        try:
            shutil.copy2(local_db, tmp_db)
            print("Copied existing db.sqlite3 to /tmp/db.sqlite3")
        except Exception as e:
            print(f"Error copying db.sqlite3: {e}")

    try:
        from django.db import connection
        tables = set(connection.introspection.table_names())
        if "django_site" not in tables or "account_security" not in tables:
            call_command("migrate", interactive=False, verbosity=0)
            call_command("bootstrap_admin", verbosity=0)
            print("Migrated /tmp/db.sqlite3")
    except Exception as e:
        print(f"Migration error: {e}")
