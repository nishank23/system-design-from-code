const { onRequest } = require("firebase-functions/v2/https");
const admin = require("firebase-admin");

admin.initializeApp();

// SMS provider contract: 20 messages per second.
const SMS_RATE_LIMIT_PER_SECOND = 20;

exports.createOrder = onRequest(
  { maxInstances: 10, concurrency: 80, timeoutSeconds: 60 },
  async (req, res) => {
    const order = await admin.firestore().collection("orders").add(req.body);
    if (req.body.notify) {
      await sendSms(req.body.phone, order.id);
    }
    res.json({ id: order.id });
  }
);

async function sendSms(phone, orderId) {
  await fetch("https://sms.example.com/v1/messages", {
    method: "POST",
    headers: { "X-Rate-Limit": String(SMS_RATE_LIMIT_PER_SECOND) },
    body: JSON.stringify({ to: phone, text: `Order ${orderId} received` }),
  });
}
