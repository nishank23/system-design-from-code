import { createClient } from "redis";

// 1,000 items, written once before the server starts.
const redis = createClient({ url: process.env.REDIS_URL });
await redis.connect();
for (let id = 1; id <= 1000; id++) await redis.hSet(`item:${id}`, { name: `item ${id}` });
await redis.quit();
