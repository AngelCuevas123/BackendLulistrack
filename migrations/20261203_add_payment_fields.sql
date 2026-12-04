-- Lulistrack 3.0: estado de cobro y Checkout Pro.
-- Ejecutar una sola vez en Supabase SQL Editor antes de desplegar el backend.
-- Los pedidos históricos se conservan como efectivo para no bloquear la operación actual.

ALTER TABLE orders
    ADD COLUMN IF NOT EXISTS payment_method VARCHAR(20) NOT NULL DEFAULT 'cash',
    ADD COLUMN IF NOT EXISTS payment_status VARCHAR(20) NOT NULL DEFAULT 'cash_on_delivery',
    ADD COLUMN IF NOT EXISTS mp_payment_id VARCHAR(80),
    ADD COLUMN IF NOT EXISTS mp_preference_id VARCHAR(100),
    ADD COLUMN IF NOT EXISTS payment_checkout_url TEXT,
    ADD COLUMN IF NOT EXISTS paid_at TIMESTAMPTZ;

CREATE INDEX IF NOT EXISTS ix_orders_mp_payment_id ON orders (mp_payment_id);
