from alembic import context

from campaign.db import meta

context.configure(connection=context.config.attributes["connection"], target_metadata=meta)
context.run_migrations()
