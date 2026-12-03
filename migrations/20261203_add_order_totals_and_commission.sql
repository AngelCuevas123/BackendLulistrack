-- Lulistrack 3.0: snapshot de importes y comisión por pedido.
-- Ejecutar una sola vez en Supabase SQL Editor antes de desplegar el backend.
-- Los pedidos históricos permanecen NULL para no inventar importes retroactivos.

ALTER TABLE orders
    ADD COLUMN IF NOT EXISTS subtotal_amount NUMERIC(12, 2),
    ADD COLUMN IF NOT EXISTS commission_rate NUMERIC(5, 4),
    ADD COLUMN IF NOT EXISTS commission_amount NUMERIC(12, 2),
    ADD COLUMN IF NOT EXISTS amount_to_collect NUMERIC(12, 2);
