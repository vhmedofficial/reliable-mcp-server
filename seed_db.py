import sqlite3
from pathlib import Path

DB_PATH = Path(__file__).parent / "catalog.db"

SAMPLE_PRODUCTS = [
    ("MCU-01", "ESP32-S3 Dev Board", "Microcontrollers", 12.50, 24, 6, "Dual-core Wi-Fi + BLE microcontroller board with USB-C."),
    ("MCU-02", "STM32 Blue Pill", "Microcontrollers", 5.90, 40, 3, "ARM Cortex-M3 32-bit microcontroller board at 72 MHz."),
    ("MCU-03", "ESP32-C3 Super Mini", "Microcontrollers", 4.80, 52, 6, "Compact RISC-V Wi-Fi + BLE board for wireless controllers."),
    ("SBC-01", "Raspberry Pi 4 Model B (4GB)", "Single Board Computers", 55.00, 7, 12, "Quad-core 64-bit SBC with dual micro-HDMI and Gigabit Ethernet."),
    ("SEN-01", "MPU6050 6-Axis IMU Sensor", "Sensors", 3.50, 65, 3, "3-axis gyroscope and 3-axis accelerometer over I2C."),
    ("SEN-02", "HC-SR04 Ultrasonic Distance Sensor", "Sensors", 2.20, 0, 3, "Non-contact ultrasonic distance module covering 2 cm to 400 cm."),
    ("SEN-03", "24V Magnetic Line Sensor Array", "Sensors", 29.00, 11, 12, "Industrial 24V magnetic guide sensor for AMR navigation."),
    ("MOT-01", "JGB37-520 12V 333RPM Geared DC Motor", "Motors", 14.00, 18, 6, "High-torque 12V metal-gear DC motor with Hall encoder."),
    ("PWR-01", "3S 12V 2550mAh Li-Ion Battery Pack", "Power", 28.00, 9, 6, "Rechargeable 12.6V lithium battery pack with integrated BMS."),
    ("PWR-02", "Smart Balance Charger (AC/DC)", "Power", 42.00, 4, 12, "Multi-chemistry 1S-6S LiPo and Li-Ion balance charger."),
]


def seed_database() -> None:
    conn = sqlite3.connect(DB_PATH)
    try:
        conn.execute("DROP TABLE IF EXISTS products")
        conn.execute(
            """
            CREATE TABLE products (
                id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                category TEXT NOT NULL,
                price_usd REAL NOT NULL CHECK (price_usd >= 0),
                stock INTEGER NOT NULL CHECK (stock >= 0),
                warranty_months INTEGER NOT NULL CHECK (warranty_months >= 0),
                description TEXT NOT NULL
            )
            """
        )
        conn.execute("CREATE INDEX idx_products_category ON products(category)")
        conn.execute("CREATE INDEX idx_products_price ON products(price_usd)")
        conn.executemany(
            """
            INSERT INTO products (id, name, category, price_usd, stock, warranty_months, description)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            SAMPLE_PRODUCTS,
        )
        conn.commit()
        count = conn.execute("SELECT COUNT(*) FROM products").fetchone()[0]
        print(f"Seeded {DB_PATH.name} successfully with {count} products.")
    finally:
        conn.close()


if __name__ == "__main__":
    seed_database()