# Questions to ask about your app

[Install the skill](../README.md#install) and open your project in a new chat. Pick a question, copy it and replace the example details with your own.

[Slow checkout](#slow-checkout) · [Busy periods](#busy-periods) · [Compare two fixes](#compare-two-fixes) · [Monthly costs](#monthly-costs) · [Store quiz](#the-store-quiz)

## Slow checkout

You can start with a symptom. If you don’t know how many orders you get, say so.

```text
Use system-design-from-code. Customers sometimes wait a long
time after they place an order. I don’t have traffic numbers.
Follow one order through the code. Where might it have to wait?
Show me what to measure first. Leave the code unchanged.
```

Look for a specific step, such as saving the order or sending a receipt. Check whether the customer has to wait for that step to finish.

## Busy periods

Give the number of orders and the time it took to receive them. A daily total can hide a lunchtime rush.

```text
Use system-design-from-code. In our busiest five minutes,
we completed 9,000 orders and queued 1,800 receipt emails.
If orders doubled, could customers have to wait for receipts?
What else should we measure?
```

That’s 30 orders and six emails added to the queue per second on average. To tell whether the queue will grow, compare how fast emails arrive with how fast the app sends them.

## Compare two fixes

```text
Use system-design-from-code. Which would help product search more,
reusing earlier results or speeding up the database lookup?
Compare both at the same traffic level. Show your assumptions.
What measurement would change your recommendation?
```

If most searches are unique, saved results may rarely help. Check how often people repeat a search before deciding what to build.

[Compare changes using the sample store](technical-guide.md#compare-proposed-changes)

## Monthly costs

```text
Use system-design-from-code. What should we change first
if traffic grows 10 times, then 100 times?
Give me a step-by-step plan with monthly AWS costs.
Cite the prices and flag any costs you can’t estimate.
```

Include your region and current setup if you know them. Looking up prices can require internet access. Treat the result as an estimate until you compare it with your actual usage and bill.

## The store quiz

Your store can look up **four orders at once**. Each lookup uses one database connection. The app allows **40 connections**.

Would raising the limit to 100 make orders load faster? Pick an answer.

<details>
<summary>Yes, the app could use more connections</summary>

For that to help, a lookup would have to wait for a connection. With only four lookups running, at least 36 of the 40 connections are still available.

</details>

<details>
<summary>No, only four lookups can run at a time</summary>

Exactly. The fifth order still has to wait for a lookup to finish. Measure how long the first four take and where the next order waits.

</details>

<details>
<summary>What would change the answer?</summary>

Suppose a new version can start many lookups at once. In the second demo, one part of the app used all ten connections available to it while 40 requests waited. Now there’s a reason to test a higher limit, provided the database has room.

</details>

[Run the demo](../README.md#try-the-demo) · [Check the numbers](technical-guide.md#understand-the-demo) · [Return to the README](../README.md)
