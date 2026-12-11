"""Create an admin console account and print its one-time setup link.

The very first super admin is created this way (from the server, never over the network); later
admins are invited from the console.

    python -m scripts.create_admin --email you@example.com --name "Your Name"
    python -m scripts.create_admin --email them@example.com --name "Their Name" --role support

The person opens the link, chooses a password and adds the account to an authenticator app. No
password ever passes through the command line or the shell history.
"""

import argparse
import asyncio
import sys

from app.core.config import get_settings
from app.core.database import SessionFactory, engine
from app.core.errors import AppError
from app.modules.admin import emails
from app.modules.admin.models import AdminRole
from app.modules.admin.team.service import create_admin


async def main(email: str, name: str, role: AdminRole) -> int:
    async with SessionFactory() as session:
        try:
            _, token = await create_admin(session, email=email, full_name=name, role=role, created_by=None)
        except AppError as exc:
            print(f"Could not create the admin: {exc.message}", file=sys.stderr)
            return 1
        await session.commit()
    await engine.dispose()
    hours = get_settings().admin_setup_link_hours
    print(f"Admin {email} ({role.value}) created.")
    print(f"Setup link (works once, expires in {hours} hours; send it privately):")
    print(emails.setup_link(token))
    return 0


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Create an admin console account")
    parser.add_argument("--email", required=True)
    parser.add_argument("--name", required=True)
    parser.add_argument("--role", choices=[r.value for r in AdminRole], default=AdminRole.SUPER_ADMIN.value)
    args = parser.parse_args()
    sys.exit(asyncio.run(main(args.email, args.name.strip()[:100], AdminRole(args.role))))
