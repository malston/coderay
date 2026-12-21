# toy_repo: rules

_1 candidate rule was dropped (1 quote not found in the file)._

Three rules decide price, shipping and status.

## Calculations

### RULE-001 · Volume discount <script>alert(1)</script>
**Source:** `billing/price.py:2-3` · **Priority:** P0 · **Confidence:** Medium

Orders over 100 get ten percent off.

Given an order  
When its total is over 100  
Then the price is 90 percent of the total

**Parameters:** threshold 100; discount 10 percent

```
if order.total > 100:
return order.total * 0.9
```

## Validations and eligibility

### RULE-002 · Only paid orders ship
**Source:** `orders/ship.py:2-3` · **Priority:** P0 · **Confidence:** High

An unpaid order cannot ship.

Given an order  
When it is not paid  
Then shipping is refused

```
if order.status != 'paid':
    raise ValueError('unpaid')
```

## State and lifecycle

### RULE-003 · Shipping marks the order shipped
**Source:** `orders/ship.py:4-5` · **Priority:** P1 · **Confidence:** Low

A shipped order is marked shipped.

Given a paid order  
When it ships  
Then its status becomes shipped

**Suspected defect:** The status is set before any carrier confirms.

````
order.status = 'shipped'
note = f'```{order.id}'
````

## Needs a subject-matter expert

### RULE-001 · Volume discount <script>alert(1)</script>
`billing/price.py:2-3` · Medium confidence

Is an order of exactly 100 meant to get the discount? <img src=x onerror=alert(1)>

### RULE-003 · Shipping marks the order shipped
`orders/ship.py:4-5` · Low confidence

Should the status wait for the carrier?
