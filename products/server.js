import { createServer } from 'node:http';
import { createStorage } from './storage.js';

const store = await createStorage();
const port = Number(process.env.PORT ?? 8003);

function reply(res, status, data) {
  console.log(`${res.req.method} ${status}`);
  res.writeHead(status, { 'Content-Type': 'application/json; charset=utf-8' });
  res.end(JSON.stringify(data));
}

async function readBody(req) {
  let size = 0;
  const chunks = [];
  for await (const chunk of req) {
    size += chunk.length;
    if (size <= 65536) chunks.push(chunk);
  }
  if (size > 65536) throw new Error('JSON body too large');
  return JSON.parse(Buffer.concat(chunks).toString('utf8'));
}

createServer(async (req, res) => {
  try {
    const { pathname } = new URL(req.url, 'http://localhost');
    const match = pathname.match(/^\/products(?:\/([1-9]\d*))?$/);
    if (pathname === '/health' && req.method === 'GET') {
      await store.health();
      return reply(res, 200, { service: 'products', status: 'ok' });
    }
    if (!match) return reply(res, 404, { error: 'Route not found' });
    const id = match[1] === undefined ? null : Number(match[1]);
    if (id !== null && !Number.isSafeInteger(id)) {
      return reply(res, 400, { error: 'Invalid ID' });
    }
    if (req.method === 'GET') {
      if (id === null) return reply(res, 200, await store.list());
      const row = await store.get(id);
      return row ? reply(res, 200, row) : reply(res, 404, { error: 'Product not found' });
    }
    if (req.method === 'DELETE' && id !== null) {
      return await store.delete(id) ? reply(res, 200, { deleted: true }) :
        reply(res, 404, { error: 'Product not found' });
    }
    if (!(id === null ? req.method === 'POST' : req.method === 'PUT')) {
      res.setHeader('Allow', id === null ? 'GET, POST' : 'GET, PUT, DELETE');
      return reply(res, 405, { error: 'Method not allowed' });
    }
    let data;
    try {
      data = await readBody(req);
    } catch {
      return reply(res, 400, { error: 'Invalid JSON body' });
    }
    const { name, description, price, stock } = data ?? {};
    const cents = typeof price === 'number' ? Math.round(price * 100) : NaN;
    if (typeof name !== 'string' || !name.trim() || name.length > 120 ||
        typeof description !== 'string' || description.length > 2000 ||
        !Number.isSafeInteger(cents) || cents < 0 || cents > 100000000000 ||
        Math.abs(price - cents / 100) > 0.0000001 ||
        !Number.isSafeInteger(stock) || stock < 0) {
      return reply(res, 400, { error: 'Invalid name, description, price or stock' });
    }
    const values = { name: name.trim(), description: description.trim(), price_cents: cents, stock };
    if (id === null) return reply(res, 201, await store.create(values));
    const updated = await store.update(id, values);
    return updated ? reply(res, 200, updated) : reply(res, 404, { error: 'Product not found' });
  } catch (error) {
    console.error(error);
    return reply(res, 500, { error: 'Internal server error' });
  }
}).listen(port, '0.0.0.0', () => console.log(`Products API listening on ${port}`));
