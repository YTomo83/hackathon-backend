CREATE TABLE IF NOT EXISTS item_images (
    item_id CHAR(36) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    `position` TINYINT UNSIGNED NOT NULL,
    object_key VARCHAR(255) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    created_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
    PRIMARY KEY (item_id, `position`),
    UNIQUE KEY uq_item_images_object_key (object_key),
    CONSTRAINT chk_item_images_position CHECK (`position` BETWEEN 1 AND 3),
    CONSTRAINT fk_item_images_item FOREIGN KEY (item_id) REFERENCES items (id)
        ON DELETE RESTRICT ON UPDATE RESTRICT
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
