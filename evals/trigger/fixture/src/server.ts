import express from 'express'
import { Pool } from 'pg'

const pool = new Pool({ max: 10 })
const app = express()
app.get('/orders/:id', async (req, res) => {
  const { rows } = await pool.query('select * from orders where id = $1', [req.params.id])
  res.json(rows[0])
})
app.listen(3000)
