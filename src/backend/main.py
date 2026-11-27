"""
FRIDAY - main.py
Hub entry point: app, startup/shutdown and routers. The phone makes every decision;
the hub stores, relays, transcribes and remembers.

  runtime.py        live connections, caches, stores (rt)
  security.py       origin/locality checks, signatures, ContextObject schema
  continuity.py     recent apps/tabs, laptop pushes, handoffs
  cards.py          cards the phone delivered: log, show on laptop, remember
  routes_*.py       HTTP, phone, laptop and voice endpoints
"""

import logging
import sys
from contextlib import asynccontextmanager
from pathlib import Path

import uvicorn
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

# Allow `python main.py` / `uvicorn main:app` from any working directory
backend_dir = str(Path(__file__).resolve().parent)
if backend_dir not in sys.path:
    sys.path.insert(0, backend_dir)

logging.basicConfig(level=logging.INFO, format="%(asctime)s | %(levelname)s | %(name)s | %(message)s")

from config import settings  # noqa: E402
from pairing import HubIdentity, Pairing  # noqa: E402
from database.chroma_store import ChromaStore  # noqa: E402
from database.sqlite_store import SQLiteStore  # noqa: E402
from discovery import start_discovery_service  # noqa: E402
from hub_state import hub  # noqa: E402
from runtime import conn_mgr, rt  # noqa: E402
import routes_android, routes_http, routes_laptop, routes_voice  # noqa: E402,E401

# Names other code and the tests reach through main
from runtime import android_connections, laptop_connections, latest_contexts, recent_apps_history, recent_tabs_history  # noqa: E402,F401
from security import validate_context_object, verify_device  # noqa: E402,F401
from continuity import update_recent_apps, update_recent_tabs  # noqa: E402,F401
from routes_voice import detect_focus_intent, generate_voice_response, build_daily_brief  # noqa: E402,F401

logger = logging.getLogger("friday.main")


def __getattr__(name):
    # main.db / main.chroma / main.voice_agent → the live stores (set in lifespan)
    if name in ("db", "chroma", "voice_agent"):
        return getattr(rt, name)
    raise AttributeError(name)


@asynccontextmanager
async def lifespan(app: FastAPI):
    logger.info("FRIDAY backend starting up …")
    rt.db = SQLiteStore(settings.SQLITE_PATH)
    rt.pairing = Pairing(HubIdentity(Path(settings.DATA_DIR)))
    if not rt.db.list_devices():
        logger.warning("No phone paired yet — open http://localhost:%s/pair on this machine.", settings.PORT)
    rt.chroma = ChromaStore(settings.CHROMA_PATH)
    hub.clear_continuity()
    conn_mgr.hydrate_from_db(rt.db)

    try:
        from agents.voice import VoiceAgent
        rt.voice_agent = VoiceAgent()
        logger.info("VoiceAgent initialized successfully.")
    except Exception as e:
        logger.warning(f"VoiceAgent unavailable (whisper.cpp not built?): {e}")
        rt.voice_agent = None
    logger.info("All stores initialised. (Decisions are made on the phone.)")

    zeroconf_instance = zeroconf_info = None
    try:
        zeroconf_instance, zeroconf_info = await start_discovery_service(settings.PORT)
    except Exception as e:
        logger.warning(f"Failed to start Zeroconf discovery: {e}")

    yield

    logger.info("FRIDAY backend shutting down …")
    if zeroconf_instance and zeroconf_info:
        try:
            await zeroconf_instance.zeroconf.async_unregister_service(zeroconf_info)
            await zeroconf_instance.async_close()
        except Exception as e:
            logger.warning(f"Failed to clean up Zeroconf: {e}")
    rt.db.close()


app = FastAPI(
    title="FRIDAY Backend",
    version="2.0.0",
    description="Local hub for the FRIDAY phone: storage, continuity, transcription, study.",
    lifespan=lifespan,
)

# Only the Chrome extension needs cross-origin access; arbitrary websites must not
# be able to read telemetry from this server.
app.add_middleware(
    CORSMiddleware,
    allow_origin_regex=r"^chrome-extension://[a-z]+$",
    allow_methods=["*"],
    allow_headers=["*"],
)

for r in (routes_http, routes_android, routes_laptop, routes_voice):
    app.include_router(r.router)


if __name__ == "__main__":
    uvicorn.run("main:app", host="0.0.0.0", port=settings.PORT, reload=settings.DEBUG, log_level="info")
