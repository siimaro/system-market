# Post System Market

Shop system for sales, stock, customers, and Zaad / eDahab payments.

## Setup

1. Copy `.env.example` to `.env`.
2. Put the local database password and a secret key in `.env`.
3. Install the Python packages, then run `python manage.py migrate` from the `shopp` folder.

## Railway

Set `DJANGO_SECRET_KEY`, attach a PostgreSQL `DATABASE_URL`, and set `SHOP_OWNER_USERNAME` plus `SHOP_OWNER_PASSWORD` so the owner login is created on deploy.
