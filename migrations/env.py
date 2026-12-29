from alembic import context

from mandor.infrastructure.persistence.tables import Base

# The caller owns the connection and its transaction, so a failed upgrade leaves no trace.
context.configure(
    connection=context.config.attributes["connection"],
    target_metadata=Base.metadata,
    render_as_batch=True,
)
with context.begin_transaction():
    context.run_migrations()
