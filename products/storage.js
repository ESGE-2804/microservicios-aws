import { mkdirSync } from 'node:fs';
import { dirname } from 'node:path';
import { DatabaseSync } from 'node:sqlite';

function sqliteProducts(path) {
  mkdirSync(dirname(path), { recursive: true });
  const db = new DatabaseSync(path);
  db.exec(`CREATE TABLE IF NOT EXISTS products (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    description TEXT NOT NULL,
    price_cents INTEGER NOT NULL CHECK (price_cents >= 0),
    stock INTEGER NOT NULL CHECK (stock >= 0)
  )`);
  const fields = 'id, name, description, price_cents / 100.0 AS price, stock';
  const find = db.prepare(`SELECT ${fields} FROM products WHERE id = ?`);
  const list = db.prepare(`SELECT ${fields} FROM products ORDER BY id`);
  const insert = db.prepare('INSERT INTO products (name, description, price_cents, stock) VALUES (?, ?, ?, ?)');
  const update = db.prepare('UPDATE products SET name = ?, description = ?, price_cents = ?, stock = ? WHERE id = ?');
  const remove = db.prepare('DELETE FROM products WHERE id = ?');
  return {
    health: () => db.prepare('SELECT id FROM products LIMIT 1').get(),
    get: (id) => find.get(id),
    list: () => list.all(),
    create: (item) => find.get(insert.run(item.name, item.description, item.price_cents, item.stock).lastInsertRowid),
    update: (id, item) => update.run(item.name, item.description, item.price_cents, item.stock, id).changes
      ? find.get(id) : null,
    delete: (id) => Boolean(remove.run(id).changes),
  };
}

async function dynamoProducts(table) {
  const { DescribeTableCommand, DynamoDBClient } = await import('@aws-sdk/client-dynamodb');
  const {
    DynamoDBDocumentClient, DeleteCommand, GetCommand, PutCommand, ScanCommand, UpdateCommand,
  } = await import('@aws-sdk/lib-dynamodb');
  const base = new DynamoDBClient({});
  const client = DynamoDBDocumentClient.from(base);
  const key = (id) => ({ id: `product#${id}` });
  const send = (Command, options = {}) => client.send(new Command({ TableName: table, ...options }));
  const present = ({ product_id, name, description, price_cents, stock }) =>
    ({ id: product_id, name, description, price: price_cents / 100, stock });

  return {
    health: () => base.send(new DescribeTableCommand({ TableName: table })),
    get: async (id) => {
      const result = await send(GetCommand, { Key: key(id), ConsistentRead: true });
      return result.Item ? present(result.Item) : null;
    },
    list: async () => {
      const rows = [];
      let start;
      do {
        const page = await send(ScanCommand, {
          ConsistentRead: true,
          FilterExpression: 'begins_with(id, :prefix)',
          ExpressionAttributeValues: { ':prefix': 'product#' },
          ExclusiveStartKey: start,
        });
        rows.push(...page.Items.map(present));
        start = page.LastEvaluatedKey;
      } while (start);
      return rows.sort((left, right) => left.id - right.id);
    },
    create: async (item) => {
      const { Attributes } = await send(UpdateCommand, {
        Key: { id: 'counter#products' }, UpdateExpression: 'ADD #counter :one',
        ExpressionAttributeNames: { '#counter': 'value' }, ExpressionAttributeValues: { ':one': 1 },
        ReturnValues: 'UPDATED_NEW',
      });
      const id = Attributes.value;
      if (!Number.isSafeInteger(id)) throw new Error('Product ID exceeds the numeric range');
      const record = { ...key(id), product_id: id, ...item };
      await send(PutCommand, { Item: record, ConditionExpression: 'attribute_not_exists(id)' });
      return present(record);
    },
    update: async (id, item) => {
      try {
        const { Attributes } = await send(UpdateCommand, {
          Key: key(id), ConditionExpression: 'attribute_exists(id)', ReturnValues: 'ALL_NEW',
          UpdateExpression: 'SET #name = :name, #description = :description, price_cents = :price, stock = :stock',
          ExpressionAttributeNames: { '#name': 'name', '#description': 'description' },
          ExpressionAttributeValues: { ':name': item.name, ':description': item.description,
            ':price': item.price_cents, ':stock': item.stock },
        });
        return present(Attributes);
      } catch (error) {
        if (error.name === 'ConditionalCheckFailedException') return null;
        throw error;
      }
    },
    delete: async (id) => {
      const result = await send(DeleteCommand, { Key: key(id), ReturnValues: 'ALL_OLD' });
      return Boolean(result.Attributes);
    },
  };
}

export async function createStorage() {
  const backend = process.env.DB_BACKEND ?? 'sqlite';
  if (backend === 'sqlite') return sqliteProducts(process.env.DB_PATH ?? 'products.db');
  if (backend === 'dynamodb' && process.env.DYNAMODB_TABLE) return dynamoProducts(process.env.DYNAMODB_TABLE);
  throw new Error('Set DB_BACKEND to sqlite or configure DYNAMODB_TABLE for dynamodb');
}
