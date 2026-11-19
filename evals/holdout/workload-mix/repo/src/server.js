const express = require("express");
const pool = require("./db");

const app = express();

app.get("/orders/:id", async (req, res) => {
  const { rows } = await pool.query("SELECT * FROM orders WHERE id = $1", [req.params.id]);
  res.json(rows[0] || null);
});

app.get("/reports/sales", async (req, res) => {
  // Scans every order of the merchant for the period on each request.
  const { rows } = await pool.query(
    "SELECT date_trunc('day', created_at) AS day, sum(total) FROM orders WHERE merchant_id = $1 " +
      "AND created_at >= now() - interval '90 days' GROUP BY 1 ORDER BY 1",
    [req.query.merchant]
  );
  res.json(rows);
});

app.listen(process.env.PORT || 3000);
