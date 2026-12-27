import os, tempfile
os.environ.update(DATABASE_URL=f"sqlite:///{tempfile.mkdtemp()}/t.db", STRIPE_SECRET_KEY="",
                  STRIPE_WEBHOOK_SECRET="whsec_test", SELLER_COUNTRY="IE", SELLER_STATE="",
                  PRICES_INCLUDE_TAX="false", ADMIN_PASSWORD="admin123")
