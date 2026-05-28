# State Machines

## Card Key

```text
unused -> locked -> delivered
unused -> invalid
locked -> unused
delivered -> returned
```

## Delivery Task

```text
pending -> sending -> delivered
pending -> manual_required
sending -> manual_required
failed -> retrying -> sending -> delivered
```

`delivery_tasks.idempotency_key` prevents duplicate successful delivery for the same account/order/rule.

## Order Delivery

```text
none -> pending -> delivered
none -> manual_required
pending -> manual_required
delivered -> delivered
```

Refunding, closed, risky, or unmatched orders are routed to `manual_required`.

## Scheduler Job

```text
enabled + due -> running -> completed -> next_run_at scheduled
enabled + due -> running -> failed -> next_run_at scheduled
disabled -> idle
```

Job results are stored in `scheduler_jobs.payload_json.last_result`.

## Delivery Link

```text
active -> used
active -> expired
active -> inactive
```

Each read increments `view_count`; reaching `max_views` marks the link `used`. Expired links are marked `expired` on access.
