-- MySQL 8.0 の対象データベースを USE してから実行する。
-- users・items・purchases は新規作成し、categories は既存の定義とデータを再利用できる。
-- users.id と items.id にはドメインモデルが生成した UUIDv4 を渡す。

CREATE TABLE users (
    id CHAR(36) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    firebase_uid VARCHAR(128) COLLATE utf8mb4_0900_bin NOT NULL,
    created_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
    PRIMARY KEY (id),
    CONSTRAINT uq_users_firebase_uid UNIQUE (firebase_uid)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

CREATE TABLE IF NOT EXISTS categories (
    id INT UNSIGNED NOT NULL AUTO_INCREMENT,
    code VARCHAR(40) NOT NULL,
    name VARCHAR(80) NOT NULL,
    PRIMARY KEY (id),
    CONSTRAINT uq_categories_code UNIQUE (code)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

CREATE TABLE items (
    id CHAR(36) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    seller_id CHAR(36) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    category_id INT UNSIGNED NOT NULL,
    title VARCHAR(120) NOT NULL,
    description TEXT NOT NULL,
    price INT UNSIGNED NOT NULL,
    item_condition VARCHAR(16) COLLATE utf8mb4_0900_bin NOT NULL,
    ship_from_prefecture_code TINYINT UNSIGNED NOT NULL,
    shipping_days_max TINYINT UNSIGNED NOT NULL,
    shipping_fee_payer VARCHAR(8) COLLATE utf8mb4_0900_bin NOT NULL,
    shipping_method VARCHAR(24) COLLATE utf8mb4_0900_bin NOT NULL,
    status VARCHAR(16) COLLATE utf8mb4_0900_bin NOT NULL DEFAULT 'listed',
    created_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
    PRIMARY KEY (id),
    INDEX idx_items_status_created_id (status, created_at, id),
    INDEX idx_items_seller (seller_id),
    INDEX idx_items_category (category_id),
    CONSTRAINT fk_items_seller FOREIGN KEY (seller_id)
        REFERENCES users (id) ON DELETE RESTRICT ON UPDATE RESTRICT,
    CONSTRAINT fk_items_category FOREIGN KEY (category_id)
        REFERENCES categories (id) ON DELETE RESTRICT ON UPDATE RESTRICT,
    CONSTRAINT chk_items_price CHECK (price > 0),
    CONSTRAINT chk_items_condition
        CHECK (item_condition IN ('new', 'like_new', 'good', 'fair', 'for_parts')),
    CONSTRAINT chk_items_prefecture CHECK (ship_from_prefecture_code BETWEEN 1 AND 47),
    CONSTRAINT chk_items_shipping_days CHECK (shipping_days_max IN (2, 4, 7)),
    CONSTRAINT chk_items_fee_payer CHECK (shipping_fee_payer IN ('seller', 'buyer')),
    CONSTRAINT chk_items_shipping_method
        CHECK (shipping_method IN ('small_packet', 'parcel', 'large_item_delivery', 'other')),
    CONSTRAINT chk_items_status CHECK (status IN ('listed', 'sold'))
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

CREATE TABLE purchases (
    id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
    item_id CHAR(36) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    buyer_id CHAR(36) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    price_at_purchase INT UNSIGNED NOT NULL,
    purchased_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
    PRIMARY KEY (id),
    CONSTRAINT uq_purchases_item UNIQUE (item_id),
    INDEX idx_purchases_buyer_date_id (buyer_id, purchased_at, id),
    CONSTRAINT fk_purchases_item FOREIGN KEY (item_id)
        REFERENCES items (id) ON DELETE RESTRICT ON UPDATE RESTRICT,
    CONSTRAINT fk_purchases_buyer FOREIGN KEY (buyer_id)
        REFERENCES users (id) ON DELETE RESTRICT ON UPDATE RESTRICT,
    CONSTRAINT chk_purchases_price CHECK (price_at_purchase > 0)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
