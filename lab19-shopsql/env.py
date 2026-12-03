"""
ShopSQL Environment (LAB 19 · Synthetic Dataset & Verifier)
===========================================================
Deterministic SQLite analytical environment (v2 hard analytical task suite):
- reset(seed): builds an in-memory SQLite DB + hidden snapshot DB + task + reference SQL
- 10 hard analytical SQL templates (Pareto cumulative share, gaps-and-islands streaks,
  rolling 30-day window, market-basket pairs, inter-order day gaps, DENSE_RANK 2nd-highest,
  weighted price drift, city-gold revenue share with zero-fill, etc.)
- Tuned after Pilot 1 (where medium tasks yielded 20/20 = 100% PASS on gemini-3.5-flash-lite,
  giving zero DPO/RL signal).
"""

from __future__ import annotations

import random
import sqlite3
from dataclasses import dataclass, asdict
from datetime import date, timedelta
from typing import Any

SCHEMA_SQL = """
CREATE TABLE customers (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    city TEXT NOT NULL,
    tier TEXT NOT NULL CHECK (tier IN ('bronze', 'silver', 'gold')),
    signup_date TEXT NOT NULL
);

CREATE TABLE products (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    category TEXT NOT NULL CHECK (category IN ('electronics', 'books', 'home', 'apparel', 'sports')),
    unit_price REAL NOT NULL,
    cost_price REAL NOT NULL,
    stock_qty INTEGER NOT NULL
);

CREATE TABLE orders (
    id INTEGER PRIMARY KEY,
    customer_id INTEGER NOT NULL REFERENCES customers(id),
    order_date TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('completed', 'pending', 'cancelled', 'returned')),
    discount_pct REAL NOT NULL
);

CREATE TABLE order_items (
    id INTEGER PRIMARY KEY,
    order_id INTEGER NOT NULL REFERENCES orders(id),
    product_id INTEGER NOT NULL REFERENCES products(id),
    quantity INTEGER NOT NULL,
    unit_price_at_sale REAL NOT NULL
);
""".strip()

CITIES = ["Hanoi", "HCMC", "Danang", "Haiphong", "Cantho"]
TIERS = ["bronze", "silver", "gold"]
CATEGORIES = ["electronics", "books", "home", "apparel", "sports"]
STATUSES = ["completed", "completed", "completed", "completed", "pending", "cancelled", "returned"]
FIRST_NAMES = [
    "An", "Binh", "Chi", "Dung", "Giang", "Ha", "Hung", "Khanh", "Lan",
    "Linh", "Minh", "Nam", "Ngoc", "Phuc", "Quang", "Thao", "Trang", "Tuan",
]
LAST_NAMES = ["Nguyen", "Tran", "Le", "Pham", "Hoang", "Vu", "Vo", "Dang", "Bui", "Do"]


@dataclass
class Task:
    task_id: str
    seed: int
    hidden_seed: int
    template_id: str
    difficulty: str
    prompt: str
    schema_sql: str
    reference_sql: str
    ordered: bool
    expected_columns: list[str]

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def build_db(seed: int) -> sqlite3.Connection:
    """Create a deterministic in-memory SQLite database from `seed`."""
    rng = random.Random(seed)
    conn = sqlite3.connect(":memory:")
    conn.executescript(SCHEMA_SQL)

    # 1. Customers (18 rows)
    base_signup = date(2024, 1, 1)
    customers = []
    for cid in range(1, 19):
        name = f"{rng.choice(LAST_NAMES)} {rng.choice(FIRST_NAMES)} {cid}"
        city = rng.choice(CITIES)
        tier = rng.choice(TIERS)
        sdate = (base_signup + timedelta(days=rng.randint(0, 360))).isoformat()
        customers.append((cid, name, city, tier, sdate))
    conn.executemany(
        "INSERT INTO customers (id, name, city, tier, signup_date) VALUES (?, ?, ?, ?, ?)",
        customers,
    )

    # 2. Products (20 rows, 4 per category — denser co-purchases & ties)
    products = []
    pid = 1
    for cat in CATEGORIES:
        for idx in range(1, 5):
            unit_price = round(rng.uniform(15.0, 220.0), 2)
            cost_price = round(unit_price * rng.uniform(0.45, 0.78), 2)
            stock_qty = rng.randint(0, 120)
            products.append((pid, f"{cat.title()} Item {idx}", cat, unit_price, cost_price, stock_qty))
            pid += 1
    conn.executemany(
        "INSERT INTO products (id, name, category, unit_price, cost_price, stock_qty) VALUES (?, ?, ?, ?, ?, ?)",
        products,
    )

    # 3. Orders (85 rows across 2025-01 to 2025-06)
    base_order = date(2025, 1, 1)
    orders = []
    for oid in range(1, 86):
        cid = rng.randint(1, 18)
        odate = (base_order + timedelta(days=rng.randint(0, 175))).isoformat()
        status = rng.choice(STATUSES)
        discount_pct = rng.choice([0.0, 0.0, 5.0, 10.0, 15.0, 20.0])
        orders.append((oid, cid, odate, status, discount_pct))
    conn.executemany(
        "INSERT INTO orders (id, customer_id, order_date, status, discount_pct) VALUES (?, ?, ?, ?, ?)",
        orders,
    )

    # 4. Order items (1-4 items per order)
    price_map = {p[0]: p[3] for p in products}
    order_items = []
    item_id = 1
    for oid, _, _, status, _ in orders:
        k = rng.randint(1, 4)
        chosen_pids = rng.sample(range(1, 21), k)
        for p in chosen_pids:
            qty = rng.randint(1, 5)
            sale_price = round(price_map[p] * rng.uniform(0.92, 1.06), 2)
            order_items.append((item_id, oid, p, qty, sale_price))
            item_id += 1
    conn.executemany(
        "INSERT INTO order_items (id, order_id, product_id, quantity, unit_price_at_sale) VALUES (?, ?, ?, ?, ?)",
        order_items,
    )
    conn.commit()
    return conn


def _make_template_task(seed: int, template_idx: int) -> tuple[str, str, str, str, bool, list[str]]:
    """Return (template_id, difficulty, prompt, reference_sql, ordered, expected_columns)."""
    rng = random.Random(seed * 31 + template_idx)

    if template_idx == 0:
        # Pareto / Cumulative revenue share cutoff (inclusive of the crossing product!)
        pct = rng.choice([40, 50, 60])
        prompt = (
            f"Find the minimal set of products that together account for at least {pct}% of total completed net revenue. "
            "Define each product's completed net revenue using the order's discount applied to item sale value, "
            "rank products from highest to lowest net revenue (tie-break by smaller product id), and include every product "
            f"up to and including the first product where the running cumulative revenue reaches or exceeds {pct}% of total completed net revenue. "
            "Return `(product_id, product_name, prod_revenue, cumulative_pct)` where `prod_revenue` is rounded to 2 decimals "
            "and `cumulative_pct` (0 to 100 scale) is rounded to 2 decimals, ordered by rank."
        )
        ref_sql = f"""
        WITH prod_rev AS (
            SELECT
                p.id AS product_id,
                p.name AS product_name,
                SUM(oi.quantity * oi.unit_price_at_sale * (1.0 - o.discount_pct / 100.0)) AS rev
            FROM orders o
            JOIN order_items oi ON oi.order_id = o.id
            JOIN products p ON p.id = oi.product_id
            WHERE o.status = 'completed'
            GROUP BY p.id, p.name
        ),
        tot AS (
            SELECT SUM(rev) AS grand_total FROM prod_rev
        ),
        cum AS (
            SELECT
                pr.product_id,
                pr.product_name,
                pr.rev,
                SUM(pr.rev) OVER (ORDER BY pr.rev DESC, pr.product_id ASC) AS cum_rev,
                SUM(pr.rev) OVER (ORDER BY pr.rev DESC, pr.product_id ASC ROWS BETWEEN UNBOUNDED PRECEDING AND 1 PRECEDING) AS prev_cum_rev,
                (SELECT grand_total FROM tot) AS grand_total
            FROM prod_rev pr
        )
        SELECT
            product_id,
            product_name,
            ROUND(rev, 2) AS prod_revenue,
            ROUND(cum_rev * 100.0 / grand_total, 2) AS cumulative_pct
        FROM cum
        WHERE COALESCE(prev_cum_rev, 0.0) * 100.0 < {pct}.0 * grand_total
        ORDER BY rev DESC, product_id ASC;
        """
        return ("pareto_cumulative_revenue", "hard", prompt, ref_sql.strip(), True, ["product_id", "product_name", "prod_revenue", "cumulative_pct"])

    if template_idx == 1:
        # Gaps-and-Islands: longest consecutive active month streak per customer
        prompt = (
            "For each customer, compute their longest streak of consecutive calendar months in which they placed at least one 'completed' order "
            "(for example, orders in 2025-01, 2025-02, 2025-03 is a streak of 3; a gap in 2025-04 resets the streak). "
            "Return only customers whose longest streak is at least 2 months: `(customer_id, name, max_streak)` "
            "ordered by `max_streak` DESC, `customer_id` ASC."
        )
        ref_sql = """
        WITH cust_months AS (
            SELECT DISTINCT
                o.customer_id,
                CAST(strftime('%Y', o.order_date) AS INTEGER) * 12
                + CAST(strftime('%m', o.order_date) AS INTEGER) AS ym_num
            FROM orders o
            WHERE o.status = 'completed'
        ),
        islands AS (
            SELECT
                customer_id,
                ym_num - ROW_NUMBER() OVER (PARTITION BY customer_id ORDER BY ym_num) AS grp
            FROM cust_months
        ),
        streaks AS (
            SELECT customer_id, grp, COUNT(*) AS streak_len
            FROM islands
            GROUP BY customer_id, grp
        ),
        best AS (
            SELECT customer_id, MAX(streak_len) AS max_streak
            FROM streaks
            GROUP BY customer_id
            HAVING MAX(streak_len) >= 2
        )
        SELECT c.id AS customer_id, c.name, b.max_streak
        FROM best b
        JOIN customers c ON c.id = b.customer_id
        ORDER BY b.max_streak DESC, c.id ASC;
        """
        return ("consecutive_month_streak", "hard", prompt, ref_sql.strip(), True, ["customer_id", "name", "max_streak"])

    if template_idx == 2:
        # Rolling 30-day completed net revenue per distinct completed order date
        top_n = rng.choice([5, 7])
        prompt = (
            f"Find the top {top_n} distinct 'completed' order dates with the highest trailing 30-day completed net revenue. "
            "For each distinct date `d` that has at least one 'completed' order, sum the net revenue of all 'completed' orders "
            "whose `order_date` falls in the inclusive 30-day window `[d - 29 days, d]` (i.e., `julianday(d) - julianday(order_date)` between 0 and 29). "
            "Return `(order_date, rolling_30d_revenue)` rounded to 2 decimals, ordered by `rolling_30d_revenue` DESC, `order_date` ASC."
        )
        ref_sql = f"""
        WITH daily AS (
            SELECT
                o.order_date,
                SUM(oi.quantity * oi.unit_price_at_sale * (1.0 - o.discount_pct / 100.0)) AS day_rev
            FROM orders o
            JOIN order_items oi ON oi.order_id = o.id
            WHERE o.status = 'completed'
            GROUP BY o.order_date
        )
        SELECT
            d1.order_date,
            ROUND(SUM(d2.day_rev), 2) AS rolling_30d_revenue
        FROM daily d1
        JOIN daily d2
          ON julianday(d1.order_date) - julianday(d2.order_date) BETWEEN 0 AND 29
        GROUP BY d1.order_date
        ORDER BY rolling_30d_revenue DESC, d1.order_date ASC
        LIMIT {top_n};
        """
        return ("rolling_30d_revenue", "hard", prompt, ref_sql.strip(), True, ["order_date", "rolling_30d_revenue"])

    if template_idx == 3:
        # Inter-order gap exceeding global average inter-order gap
        prompt = (
            "Consider consecutive 'completed' orders placed by the same customer (ordered by `order_date` ASC, `order_id` ASC). "
            "Compute the gap in days between each consecutive pair of completed orders for a customer. "
            "Find all customers whose maximum inter-order gap is strictly greater than the global average inter-order gap across all consecutive pairs of all customers. "
            "Return `(customer_id, name, max_gap_days)` where `max_gap_days` is an integer, ordered by `max_gap_days` DESC, `customer_id` ASC."
        )
        ref_sql = """
        WITH ordered_completed AS (
            SELECT
                customer_id,
                id AS order_id,
                order_date,
                LAG(order_date) OVER (PARTITION BY customer_id ORDER BY order_date ASC, id ASC) AS prev_date
            FROM orders
            WHERE status = 'completed'
        ),
        gaps AS (
            SELECT
                customer_id,
                CAST(julianday(order_date) - julianday(prev_date) AS INTEGER) AS gap_days
            FROM ordered_completed
            WHERE prev_date IS NOT NULL
        ),
        global_avg AS (
            SELECT AVG(gap_days) AS avg_gap FROM gaps
        )
        SELECT
            c.id AS customer_id,
            c.name,
            MAX(g.gap_days) AS max_gap_days
        FROM gaps g
        JOIN customers c ON c.id = g.customer_id
        GROUP BY c.id, c.name
        HAVING MAX(g.gap_days) > (SELECT avg_gap FROM global_avg)
        ORDER BY max_gap_days DESC, c.id ASC;
        """
        return ("inter_order_gap_above_avg", "hard", prompt, ref_sql.strip(), True, ["customer_id", "name", "max_gap_days"])

    if template_idx == 4:
        # Market basket: co-purchased product pairs in completed orders
        prompt = (
            "Find all pairs of distinct products `(product_a_id, product_b_id)` with `product_a_id < product_b_id` "
            "that were purchased together in at least 2 distinct 'completed' orders. "
            "For each qualifying pair, also compute the total combined units (`SUM(a.quantity + b.quantity)`) across those shared completed orders. "
            "Return `(product_a_id, product_b_id, shared_orders, total_units)` ordered by `shared_orders` DESC, `total_units` DESC, `product_a_id` ASC, `product_b_id` ASC."
        )
        ref_sql = """
        SELECT
            a.product_id AS product_a_id,
            b.product_id AS product_b_id,
            COUNT(DISTINCT o.id) AS shared_orders,
            SUM(a.quantity + b.quantity) AS total_units
        FROM orders o
        JOIN order_items a ON a.order_id = o.id
        JOIN order_items b ON b.order_id = o.id AND a.product_id < b.product_id
        WHERE o.status = 'completed'
        GROUP BY a.product_id, b.product_id
        HAVING COUNT(DISTINCT o.id) >= 2
        ORDER BY shared_orders DESC, total_units DESC, product_a_id ASC, product_b_id ASC;
        """
        return ("market_basket_pairs", "hard", prompt, ref_sql.strip(), True, ["product_a_id", "product_b_id", "shared_orders", "total_units"])

    if template_idx == 5:
        # Second-highest distinct completed net revenue product per category
        prompt = (
            "For each product category, find the product(s) with the SECOND-highest distinct total 'completed' net revenue in that category "
            "(compare exact rounded-to-2-decimals product revenues using dense ranking; omit categories with fewer than 2 distinct revenue values). "
            "Return `(category, product_id, product_name, net_revenue)` ordered by `category` ASC, `product_id` ASC."
        )
        ref_sql = """
        WITH prod_rev AS (
            SELECT
                p.category,
                p.id AS product_id,
                p.name AS product_name,
                ROUND(SUM(oi.quantity * oi.unit_price_at_sale * (1.0 - o.discount_pct / 100.0)), 2) AS net_revenue
            FROM orders o
            JOIN order_items oi ON oi.order_id = o.id
            JOIN products p ON p.id = oi.product_id
            WHERE o.status = 'completed'
            GROUP BY p.category, p.id, p.name
        ),
        ranked AS (
            SELECT
                category,
                product_id,
                product_name,
                net_revenue,
                DENSE_RANK() OVER (PARTITION BY category ORDER BY net_revenue DESC) AS drk
            FROM prod_rev
        )
        SELECT category, product_id, product_name, net_revenue
        FROM ranked
        WHERE drk = 2
        ORDER BY category ASC, product_id ASC;
        """
        return ("second_highest_per_category", "hard", prompt, ref_sql.strip(), True, ["category", "product_id", "product_name", "net_revenue"])

    if template_idx == 6:
        # Weighted average effective sale price below catalog price AND positive net profit
        prompt = (
            "Find products whose quantity-weighted average effective unit sale price on 'completed' orders "
            "(after applying each order's discount) is strictly lower than the product's current catalog `unit_price`, "
            "AND whose total net profit on 'completed' orders (effective revenue minus `quantity * cost_price`) is strictly positive. "
            "Return `(product_id, name, weighted_eff_price, catalog_price, net_profit)` with all numeric values rounded to 2 decimals, "
            "ordered by `net_profit` DESC, `product_id` ASC."
        )
        ref_sql = """
        SELECT
            p.id AS product_id,
            p.name,
            ROUND(
                SUM(oi.quantity * oi.unit_price_at_sale * (1.0 - o.discount_pct / 100.0))
                / SUM(oi.quantity),
                2
            ) AS weighted_eff_price,
            ROUND(p.unit_price, 2) AS catalog_price,
            ROUND(
                SUM(oi.quantity * (oi.unit_price_at_sale * (1.0 - o.discount_pct / 100.0) - p.cost_price)),
                2
            ) AS net_profit
        FROM orders o
        JOIN order_items oi ON oi.order_id = o.id
        JOIN products p ON p.id = oi.product_id
        WHERE o.status = 'completed'
        GROUP BY p.id, p.name, p.unit_price
        HAVING (
            SUM(oi.quantity * oi.unit_price_at_sale * (1.0 - o.discount_pct / 100.0))
            / SUM(oi.quantity)
        ) < p.unit_price
           AND SUM(oi.quantity * (oi.unit_price_at_sale * (1.0 - o.discount_pct / 100.0) - p.cost_price)) > 0
        ORDER BY net_profit DESC, p.id ASC;
        """
        return ("weighted_price_drift_profit", "hard", prompt, ref_sql.strip(), True, ["product_id", "name", "weighted_eff_price", "catalog_price", "net_profit"])

    if template_idx == 7:
        # First-order vs Repeat-order revenue split per month
        prompt = (
            "Classify every 'completed' order as either a customer's FIRST-EVER completed order (earliest by `order_date` ASC, `order_id` ASC) "
            "or a REPEAT completed order. "
            "For each month (`YYYY-MM`) that has at least one completed order, compute the percentage of that month's completed net revenue "
            "coming from REPEAT orders (0.0 to 100.0, rounded to 2 decimals). "
            "Return `(month, repeat_revenue_pct)` ordered by `month` ASC."
        )
        ref_sql = """
        WITH ord_ranked AS (
            SELECT
                o.id AS order_id,
                strftime('%Y-%m', o.order_date) AS month,
                o.discount_pct,
                ROW_NUMBER() OVER (PARTITION BY o.customer_id ORDER BY o.order_date ASC, o.id ASC) AS cust_ord_num
            FROM orders o
            WHERE o.status = 'completed'
        ),
        ord_rev AS (
            SELECT
                r.month,
                r.cust_ord_num,
                SUM(oi.quantity * oi.unit_price_at_sale * (1.0 - r.discount_pct / 100.0)) AS rev
            FROM ord_ranked r
            JOIN order_items oi ON oi.order_id = r.order_id
            GROUP BY r.order_id, r.month, r.cust_ord_num
        )
        SELECT
            month,
            ROUND(
                SUM(CASE WHEN cust_ord_num > 1 THEN rev ELSE 0.0 END) * 100.0 / SUM(rev),
                2
            ) AS repeat_revenue_pct
        FROM ord_rev
        GROUP BY month
        ORDER BY month ASC;
        """
        return ("monthly_repeat_revenue_pct", "hard", prompt, ref_sql.strip(), True, ["month", "repeat_revenue_pct"])

    if template_idx == 8:
        # Customer who dominates a single category (>60% of their completed net spend in one category) with >=2 completed orders
        thresh = rng.choice([55, 60, 65])
        prompt = (
            f"Find customers who have at least 2 distinct 'completed' orders AND spend strictly more than {thresh}% "
            "of their total completed net spend on a single product category. "
            "Return `(customer_id, name, dominant_category, category_share_pct)` where `category_share_pct` (0–100) is rounded to 2 decimals, "
            "ordered by `category_share_pct` DESC, `customer_id` ASC."
        )
        ref_sql = f"""
        WITH cust_cat AS (
            SELECT
                c.id AS customer_id,
                c.name,
                p.category,
                SUM(oi.quantity * oi.unit_price_at_sale * (1.0 - o.discount_pct / 100.0)) AS cat_rev
            FROM customers c
            JOIN orders o ON o.customer_id = c.id
            JOIN order_items oi ON oi.order_id = o.id
            JOIN products p ON p.id = oi.product_id
            WHERE o.status = 'completed'
            GROUP BY c.id, c.name, p.category
        ),
        cust_tot AS (
            SELECT
                o.customer_id,
                COUNT(DISTINCT o.id) AS completed_cnt,
                SUM(oi.quantity * oi.unit_price_at_sale * (1.0 - o.discount_pct / 100.0)) AS tot_rev
            FROM orders o
            JOIN order_items oi ON oi.order_id = o.id
            WHERE o.status = 'completed'
            GROUP BY o.customer_id
            HAVING COUNT(DISTINCT o.id) >= 2
        )
        SELECT
            cc.customer_id,
            cc.name,
            cc.category AS dominant_category,
            ROUND(cc.cat_rev * 100.0 / ct.tot_rev, 2) AS category_share_pct
        FROM cust_cat cc
        JOIN cust_tot ct ON ct.customer_id = cc.customer_id
        WHERE (cc.cat_rev * 100.0 / ct.tot_rev) > {thresh}.0
        ORDER BY category_share_pct DESC, cc.customer_id ASC;
        """
        return ("dominant_category_customers", "hard", prompt, ref_sql.strip(), True, ["customer_id", "name", "dominant_category", "category_share_pct"])

    # template_idx == 9: City gold-tier revenue share including cities with 0 gold revenue
    prompt = (
        "For EVERY city present in the `customers` table, compute the percentage of that city's total 'completed' net revenue "
        "generated by 'gold' tier customers (0.0 if a city has completed orders but no gold revenue, or 0.0 if no completed orders). "
        "Also include the count of distinct customers in that city who placed at least one 'completed' order. "
        "Return `(city, active_customers, gold_revenue_pct)` with `gold_revenue_pct` rounded to 2 decimals, ordered by `gold_revenue_pct` DESC, `city` ASC."
    )
    ref_sql = """
    WITH city_list AS (
        SELECT DISTINCT city FROM customers
    ),
    city_rev AS (
        SELECT
            c.city,
            COUNT(DISTINCT c.id) AS active_customers,
            SUM(oi.quantity * oi.unit_price_at_sale * (1.0 - o.discount_pct / 100.0)) AS total_rev,
            SUM(CASE WHEN c.tier = 'gold' THEN oi.quantity * oi.unit_price_at_sale * (1.0 - o.discount_pct / 100.0) ELSE 0.0 END) AS gold_rev
        FROM customers c
        JOIN orders o ON o.customer_id = c.id
        JOIN order_items oi ON oi.order_id = o.id
        WHERE o.status = 'completed'
        GROUP BY c.city
    )
    SELECT
        cl.city,
        COALESCE(cr.active_customers, 0) AS active_customers,
        CASE
            WHEN COALESCE(cr.total_rev, 0.0) = 0.0 THEN 0.0
            ELSE ROUND(cr.gold_rev * 100.0 / cr.total_rev, 2)
        END AS gold_revenue_pct
    FROM city_list cl
    LEFT JOIN city_rev cr ON cr.city = cl.city
    ORDER BY gold_revenue_pct DESC, cl.city ASC;
    """
    return ("city_gold_revenue_share", "hard", prompt, ref_sql.strip(), True, ["city", "active_customers", "gold_revenue_pct"])


NUM_TEMPLATES = 10


class ShopSQLEnv:
    """Environment managing deterministic SQLite tasks and hidden snapshots."""

    def reset(self, seed: int) -> Task:
        template_idx = seed % NUM_TEMPLATES
        hidden_seed = seed + 100_000

        # Ensure reference solution returns at least 1 row on both primary & hidden DB
        for offset in range(15):
            s = seed + offset * 1000
            hs = hidden_seed + offset * 1000
            tid, diff, prompt, ref_sql, ordered, cols = _make_template_task(s, template_idx)
            c1 = build_db(s)
            c2 = build_db(hs)
            try:
                r1 = c1.execute(ref_sql).fetchall()
                r2 = c2.execute(ref_sql).fetchall()
            finally:
                c1.close()
                c2.close()
            if len(r1) > 0 and len(r2) > 0:
                return Task(
                    task_id=f"shopsql_{seed:03d}_{tid}",
                    seed=s,
                    hidden_seed=hs,
                    template_id=tid,
                    difficulty=diff,
                    prompt=prompt,
                    schema_sql=SCHEMA_SQL,
                    reference_sql=ref_sql,
                    ordered=ordered,
                    expected_columns=cols,
                )
        raise RuntimeError(f"Could not find solvable non-empty task for seed={seed}")

    def build_prompt_messages(self, task: Task) -> list[dict[str, str]]:
        system_msg = (
            "You are a SQLite data analyst. Given a SQLite database schema and a question, "
            "write a single read-only SQLite SELECT query that answers the question accurately.\n"
            "Output your final SQL inside exactly ONE ```sql ... ``` fenced code block. "
            "Do not include multiple SQL blocks or write statements (INSERT/UPDATE/DELETE/DROP)."
        )
        user_msg = (
            f"### SQLite Schema\n```sql\n{task.schema_sql}\n```\n\n"
            f"### Question\n{task.prompt}\n\n"
            "Provide exactly ONE ```sql ... ``` block."
        )
        return [
            {"role": "system", "content": system_msg},
            {"role": "user", "content": user_msg},
        ]


if __name__ == "__main__":
    env = ShopSQLEnv()
    for s in range(30):
        t = env.reset(s)
        conn = build_db(t.seed)
        rows = conn.execute(t.reference_sql).fetchall()
        conn.close()
        assert len(rows) > 0, f"Empty reference result on seed {s}"
    print(f"Sanity check PASSED: 30/30 deterministic hard tasks solvable & non-empty across {NUM_TEMPLATES} templates.")
