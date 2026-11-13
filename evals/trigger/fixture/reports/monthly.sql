select customer_id, sum(total) from orders where created_at > now() - interval '30 days' group by 1;
