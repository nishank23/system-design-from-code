import { Pool } from "pg";

// One pool per function instance; Vercel runs as many instances as traffic needs.
export const pool = new Pool({ connectionString: process.env.DATABASE_URL, max: 10 });
