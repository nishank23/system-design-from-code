const { Pool } = require("pg");

// One pool per process; production runs one process per container.
module.exports = new Pool({ connectionString: process.env.DATABASE_URL, max: 16 });
