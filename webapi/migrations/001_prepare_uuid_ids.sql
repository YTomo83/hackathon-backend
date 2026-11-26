-- 数値IDで作成済みの業務テーブルをUUIDに移行するための準備。
-- 対象DBを選択し、移行対象への書き込みを止めてから実行する。
-- エラーが出た場合は ROLLBACK し、テーブルの切り替えは行わない。

CREATE TABLE users_uuid LIKE users;
CREATE TABLE items_uuid LIKE items;
CREATE TABLE purchases_uuid LIKE purchases;

ALTER TABLE users_uuid
    MODIFY id CHAR(36) CHARACTER SET ascii COLLATE ascii_bin NOT NULL;

-- CREATE TABLE ... LIKE は外部キーをコピーしないため、参照を作り直す。
ALTER TABLE items_uuid
    MODIFY id CHAR(36) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    MODIFY seller_id CHAR(36) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    ADD CONSTRAINT fk_items_uuid_seller FOREIGN KEY (seller_id)
        REFERENCES users_uuid (id) ON DELETE RESTRICT ON UPDATE RESTRICT,
    ADD CONSTRAINT fk_items_uuid_category FOREIGN KEY (category_id)
        REFERENCES categories (id) ON DELETE RESTRICT ON UPDATE RESTRICT;

ALTER TABLE purchases_uuid
    MODIFY item_id CHAR(36) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    MODIFY buyer_id CHAR(36) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    ADD CONSTRAINT fk_purchases_uuid_item FOREIGN KEY (item_id)
        REFERENCES items_uuid (id) ON DELETE RESTRICT ON UPDATE RESTRICT,
    ADD CONSTRAINT fk_purchases_uuid_buyer FOREIGN KEY (buyer_id)
        REFERENCES users_uuid (id) ON DELETE RESTRICT ON UPDATE RESTRICT;

CREATE TEMPORARY TABLE uuid_id_map (
    entity ENUM('user', 'item') NOT NULL,
    old_id BIGINT UNSIGNED NOT NULL,
    new_id CHAR(36) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    PRIMARY KEY (entity, old_id),
    UNIQUE (new_id)
) ENGINE=InnoDB;

START TRANSACTION;

-- UUIDv4のバージョンを4、バリアントを8〜bに固定する。
INSERT INTO uuid_id_map (entity, old_id, new_id)
SELECT entity, id, LOWER(CONCAT(
    HEX(RANDOM_BYTES(4)), '-', HEX(RANDOM_BYTES(2)), '-4',
    SUBSTRING(HEX(RANDOM_BYTES(2)), 2), '-',
    ELT(1 + (ORD(RANDOM_BYTES(1)) & 3), '8', '9', 'a', 'b'),
    SUBSTRING(HEX(RANDOM_BYTES(2)), 2), '-', HEX(RANDOM_BYTES(6))
))
FROM (
    SELECT 'user' AS entity, id FROM users
    UNION ALL
    SELECT 'item', id FROM items
) AS old_ids;

INSERT INTO users_uuid (id, firebase_uid, created_at)
SELECT m.new_id, u.firebase_uid, u.created_at
FROM users AS u
JOIN uuid_id_map AS m ON m.entity = 'user' AND m.old_id = u.id;

INSERT INTO items_uuid (
    id, seller_id, category_id, title, description, price, item_condition,
    ship_from_prefecture_code, shipping_days_max, shipping_fee_payer,
    shipping_method, status, created_at
)
SELECT m.new_id, new_seller.id, i.category_id, i.title, i.description, i.price,
       i.item_condition, i.ship_from_prefecture_code, i.shipping_days_max,
       i.shipping_fee_payer, i.shipping_method, i.status, i.created_at
FROM items AS i
JOIN uuid_id_map AS m ON m.entity = 'item' AND m.old_id = i.id
JOIN users AS seller ON seller.id = i.seller_id
JOIN users_uuid AS new_seller ON new_seller.firebase_uid = seller.firebase_uid;

INSERT INTO purchases_uuid (id, item_id, buyer_id, price_at_purchase, purchased_at)
SELECT p.id, m.new_id, new_buyer.id, p.price_at_purchase, p.purchased_at
FROM purchases AS p
JOIN uuid_id_map AS m ON m.entity = 'item' AND m.old_id = p.item_id
JOIN users AS buyer ON buyer.id = p.buyer_id
JOIN users_uuid AS new_buyer ON new_buyer.firebase_uid = buyer.firebase_uid;

SELECT 'users' AS table_name, (SELECT COUNT(*) FROM users) AS old_count,
       (SELECT COUNT(*) FROM users_uuid) AS uuid_count
UNION ALL
SELECT 'items', (SELECT COUNT(*) FROM items), (SELECT COUNT(*) FROM items_uuid)
UNION ALL
SELECT 'purchases', (SELECT COUNT(*) FROM purchases), (SELECT COUNT(*) FROM purchases_uuid);

-- 件数とエラーの有無を確認後、このセッションで COMMIT する。
