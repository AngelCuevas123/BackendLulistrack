import os
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from database import engine, Base
import models

from firebase_config import inicializar_firebase
from routers import orders, drivers, inventory, routes, addresses, finance, payments


Base.metadata.create_all(bind=engine)


@asynccontextmanager
async def lifespan(app: FastAPI):
    inicializar_firebase()
    print("Firebase Admin SDK inicializado correctamente")
    yield
    print("Servidor de Lulistrack detenido")


app = FastAPI(
    title="Lulistrack API",
    description="Backend oficial para la gestión de entregas, inventario, rutas y finanzas de Lulistrack",
    version="1.1.0",
    lifespan=lifespan
)

origins = os.getenv(
    "CORS_ORIGINS",
    "https://lulistrack-dashboard.vercel.app,http://localhost:5173,http://127.0.0.1:5173"
).split(",")

app.add_middleware(
    CORSMiddleware,
    allow_origins=[origin.strip() for origin in origins],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"]
)

app.include_router(orders.router)
app.include_router(drivers.router)
app.include_router(inventory.router)
app.include_router(routes.router)
app.include_router(addresses.router)
app.include_router(finance.router)
app.include_router(payments.router)


@app.get("/")
def root():
    return {"message": "Servidor de Lulistrack corriendo al 100%"}


@app.get("/health")
def health():
    return {"status": "ok", "message": "Lulistrack API funcionando correctamente"}
