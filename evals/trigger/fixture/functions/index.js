const { onSchedule } = require('firebase-functions/v2/scheduler')
const { onRequest } = require('firebase-functions/v2/https')

exports.nightlyReport = onSchedule({ schedule: '0 2 * * *', timeoutSeconds: 540 }, async () => {
  const users = await db.collection('users').get()
  for (const u of users.docs) await buildReport(u)
})

exports.api = onRequest(async (req, res) => res.json(await listOrders(req.query.uid)))
