"""Create a customer and print its API key ONCE.

    docker compose exec backend python -m app.scripts.create_customer "Customer A"
"""

import sys

from app.config import get_settings
from app.db import create_all, init_engine, session_factory
from app.models import Customer
from app.security import generate_api_key, hash_api_key


def main() -> None:
    if len(sys.argv) != 2 or not sys.argv[1].strip():
        sys.exit('usage: python -m app.scripts.create_customer "Customer name"')
    init_engine(get_settings().database_url)
    create_all()
    key = generate_api_key()
    db = session_factory()
    try:
        customer = Customer(name=sys.argv[1].strip(), api_key_hash=hash_api_key(key), api_key_prefix=key[:8])
        db.add(customer)
        db.commit()
        print(f"customer_id={customer.id}")
        print(f"name={customer.name}")
        print(f"api_key={key}")
        print("Store this key now; only its hash is kept in the database.", file=sys.stderr)
    finally:
        db.close()


if __name__ == "__main__":
    main()
