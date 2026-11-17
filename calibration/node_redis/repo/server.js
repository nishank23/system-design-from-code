import express from "express";
import { createClient } from "redis";

// One process, one event loop, one Redis connection shared by every request.
const redis = createClient({ url: process.env.REDIS_URL });
await redis.connect();

const app = express();

app.get("/items/:id", async (req, res) => {
  const key = `item:${req.params.id}`;
  const [item, views] = await Promise.all([redis.hGetAll(key), redis.incr(`views:${req.params.id}`)]);
  if (!item.name) return res.status(404).send("not found");
  res.json({ id: Number(req.params.id), name: item.name, views });
});

const port = Number(process.env.PORT || 3000);
app.listen(port, () => console.log(`listening on ${port}`));
