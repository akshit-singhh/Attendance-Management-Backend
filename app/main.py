import os
import asyncio
import logging
from contextlib import asynccontextmanager
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles

from app.core.config import settings
from app.api.v1 import auth, health, notifications
from app.api.v1.mobile import attendance as mobile_attendance
from app.api.v1.mobile import student as mobile_student
from app.api.v1.web import management as web_management
from app.api.v1.web import corrections as web_corrections
from app.api.v1.web import leaves as web_leaves
from app.api.v1.mobile import leaves as mobile_leaves
from app.api.v1.mobile import timetable as mobile_timetable
from app.api.v1.web import timetable as web_timetable
from app.api.v1.web import dashboard
from app.api.v1.web import audit as web_audit
from app.api.v1.web import credits as web_credits
from app.api.v1.web import academic_reports as web_academic_reports

from app.create_admin import init_admin

@asynccontextmanager
async def lifespan(app: FastAPI):
    """
    Lifecycle manager for FastAPI. 
    Runs startup tasks before the server starts accepting requests.
    """
    try:
        await init_admin()
    except Exception as e:
        print(f"Admin initialization skipped/failed: {e}")

    # Self-healing crash recovery for notifications interrupted mid-delivery
    async def _safe_recovery():
        try:
            from app.api.v1.notifications import recover_interrupted_notifications
            await recover_interrupted_notifications()
        except Exception as e:
            logging.getLogger("attendance.notifications").exception(f"[RECOVERY] Notification recovery scan failed: {e}")

    _recovery_task = asyncio.create_task(_safe_recovery())
    app.state.recovery_task = _recovery_task
    
    yield 

app = FastAPI(
    title=settings.PROJECT_NAME,
    version=settings.VERSION,
    openapi_url=f"{settings.API_V1_STR}/openapi.json",
    lifespan=lifespan
)

# CORS configuration - read allowed origins from ALLOWED_ORIGINS env var (comma-separated), default to localhost for dev
allowed_origins_env = os.getenv("ALLOWED_ORIGINS", "")
if allowed_origins_env.strip():
    allowed_origins = [orig.strip() for orig in allowed_origins_env.split(",") if orig.strip()]
else:
    allowed_origins = [
        "http://localhost:5173",
        "http://127.0.0.1:5173",
        "http://localhost:3000",
        "http://127.0.0.1:3000",
    ]

app.add_middleware(
    CORSMiddleware,
    allow_origins=allowed_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Mount static directory for local file uploads
os.makedirs("uploads", exist_ok=True)
app.mount("/static/uploads", StaticFiles(directory="uploads"), name="uploads")


# --- API ROUTER REGISTRATION ---

# Health Endpoint
app.include_router(health.router, prefix="/health", tags=["Health"])
app.include_router(health.router, prefix=f"{settings.API_V1_STR}/health", tags=["Health"])

# Notification & Communications Router
app.include_router(
    notifications.router,
    prefix=f"{settings.API_V1_STR}/notifications",
    tags=["Notifications"]
)


app.include_router(
    auth.router, 
    prefix=f"{settings.API_V1_STR}/auth", 
    tags=["Authentication"]
)

app.include_router(
    mobile_attendance.router,
    prefix=f"{settings.API_V1_STR}/mobile/attendance",
    tags=["Mobile API"]
)

app.include_router(
    mobile_student.router,
    prefix=f"{settings.API_V1_STR}/mobile/student",
    tags=["Mobile Student API"]
)

app.include_router(
    web_corrections.router,
    prefix=f"{settings.API_V1_STR}/web/corrections",
    tags=["Web Admin API"]
)

app.include_router(
    web_management.router,
    prefix=f"{settings.API_V1_STR}/web/management",
    tags=["Web Admin API"]
)

app.include_router(
    web_leaves.router,
    prefix=f"{settings.API_V1_STR}/web/leaves",
    tags=["Web Admin API"]
)

app.include_router(
    mobile_leaves.router,
    prefix=f"{settings.API_V1_STR}/mobile/leaves",
    tags=["Mobile Student API"]
)

app.include_router(
    mobile_timetable.router,
    prefix=f"{settings.API_V1_STR}/mobile/timetable",
    tags=["Mobile Timetable API"]
)

app.include_router(
    dashboard.router, 
    prefix="/api/v1/admin/dashboard", 
    tags=["Admin Dashboard"]
)

# <-- 2. Register the audit logs & attendance sessions router directly in main.py
app.include_router(
    web_audit.router,
    prefix=f"{settings.API_V1_STR}/web/audit-logs",
    tags=["Web Admin API"]
)
app.include_router(
    web_audit.router,
    prefix=f"{settings.API_V1_STR}/web/attendance-sessions",
    tags=["Attendance Sessions"]
)

# Timetable Router (Official Samay Live Proxy + Local DB)
app.include_router(
    web_timetable.router,
    prefix=f"{settings.API_V1_STR}/web/timetable",
    tags=["Timetable"]
)

# Credit & Faculty Workload Management Router
app.include_router(
    web_credits.router,
    prefix=f"{settings.API_V1_STR}/web/credits",
    tags=["Credits & Workload"]
)

app.include_router(
    web_academic_reports.router,
    prefix=f"{settings.API_V1_STR}/web/academic",
    tags=["HOD and Coordinator Academic API"]
)

@app.get("/")
def root():
    return {"message": "Attendance API is running"}
