"""Kraken replaces Binance

The Binance sync is gone. Its positions become Kraken positions
(`sync_source = 'kraken'`): they keep their cost, are priced by Kraken, and the
first Kraken sync adopts the coins still held and shows the others as
« retirée ». The account that received them is kept as Kraken's; every other
`binance_*` setting — the key and the secret included — leaves the database.
Binance prices leave the price cache.

Idempotent: a second run finds nothing to change.

Revision ID: 023_binance_to_kraken
Revises: 022_profile_pin
Create Date: 2026-12-12

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "023_binance_to_kraken"
down_revision: Union[str, None] = "022_profile_pin"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()
    tables = set(sa.inspect(bind).get_table_names())
    if "holdings" in tables:
        bind.execute(sa.text("UPDATE holdings SET sync_source = 'kraken' WHERE sync_source = 'binance'"))
    if "settings" in tables:
        bind.execute(sa.text(
            "INSERT INTO settings (profile_id, key, value) "
            "SELECT profile_id, 'kraken_account_id', value FROM settings b "
            "WHERE b.key = 'binance_account_id' AND NOT EXISTS ("
            "  SELECT 1 FROM settings k WHERE k.key = 'kraken_account_id' AND k.profile_id IS b.profile_id)"
        ))
        bind.execute(sa.text("DELETE FROM settings WHERE key LIKE 'binance\\_%' ESCAPE '\\'"))
    if "price_cache" in tables:
        bind.execute(sa.text("DELETE FROM price_cache WHERE ticker LIKE 'BINANCE:%'"))


def downgrade() -> None:
    # The Binance key cannot come back; the positions stay Kraken's.
    pass
