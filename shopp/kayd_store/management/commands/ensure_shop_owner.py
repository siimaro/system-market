import os

from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand

from kayd_store.models import StaffProfile


class Command(BaseCommand):
    help = "Create or update the shop owner from SHOP_OWNER_USERNAME and SHOP_OWNER_PASSWORD."

    def handle(self, *args, **options):
        username = os.environ.get("SHOP_OWNER_USERNAME", "").strip()
        password = os.environ.get("SHOP_OWNER_PASSWORD", "").strip()
        if not username or not password:
            self.stdout.write("Shop owner variables are not set.")
            return

        User = get_user_model()
        user, _created = User.objects.get_or_create(username=username)
        user.is_staff = True
        user.is_superuser = True
        user.is_active = True
        user.set_password(password)
        user.save()
        StaffProfile.objects.update_or_create(
            user=user,
            defaults={
                "role": StaffProfile.OWNER,
                "can_pos": True,
                "can_purchases": True,
                "can_expenses": True,
                "can_inventory": True,
                "can_products": True,
                "can_accounts": True,
                "can_suppliers": True,
                "can_customers": True,
                "can_reports": True,
                "can_settings": True,
            },
        )
        self.stdout.write(f"Shop owner ready: {username}")
