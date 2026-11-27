import { pool } from "@/lib/db";

export async function GET(request: Request) {
  const id = new URL(request.url).searchParams.get("id");
  const { rows } = await pool.query("SELECT id, total, status FROM orders WHERE id = $1", [id]);
  return Response.json(rows[0] ?? null);
}
