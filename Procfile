web: cd shopp && python manage.py migrate --noinput && python manage.py collectstatic --noinput && python manage.py ensure_shop_owner && gunicorn config.wsgi:application --bind 0.0.0.0:$PORT
