"""Aegra ASGI app configured to transport SSE events over Redis Streams."""

from deep_agent_server.redis_stream_broker import install_redis_stream_broker

install_redis_stream_broker()

# Importing Aegra's worker module also imports the global SSE broker, so install
# the SSE replacement before importing the queue replacement.
from deep_agent_server.redis_stream_queue import install_redis_stream_queue  # noqa: E402

install_redis_stream_queue()

# Import after installing the broker: aegra_api.services.broker creates its
# global manager while aegra_api.main is imported.
from aegra_api.main import app  # noqa: E402,F401
from deep_agent_server.skill_api import manager as skill_manager  # noqa: E402
from deep_agent_server.skill_api import router as skill_router  # noqa: E402
from deep_agent_server.skill_manager import seed_builtin_skills  # noqa: E402
from deep_agent_server.usage_api import router as usage_router  # noqa: E402

seed_builtin_skills(skill_manager)
app.include_router(skill_router)
app.include_router(usage_router)

