"""Can a trained model guess a shop's sales of a new product better than our rule? (decision 11)

We hide a tenth of the known sales, guess them from the rest, and repeat until every one has been
guessed once. The rule is the one the agent really uses. If a model ever clearly beats it, for
example on Marico's real data, it can replace `similar_shops_sell` in sales_brain/suggest.py.

This needs scikit-learn, which the agent doesn't: `pip install scikit-learn`.
Run `python -m experiments.first_order`. It takes a few minutes and only reads the workbook.
"""

import warnings
from dataclasses import replace

import numpy as np
from sklearn.ensemble import HistGradientBoostingRegressor
from sklearn.exceptions import ConvergenceWarning
from sklearn.linear_model import Ridge
from sklearn.model_selection import KFold
from sklearn.neural_network import MLPRegressor

from sales_brain.data import Data, Purchase, load
from sales_brain.shelf import DAYS_IN_MONTH
from sales_brain.suggest import similar_shops_sell

BIG = (512, 512, 256)
MODELS = {
    "Linear model": lambda: Ridge(30),
    "Decision trees": lambda: HistGradientBoostingRegressor(
        loss="absolute_error", max_iter=80, learning_rate=0.05, max_leaf_nodes=8, random_state=0
    ),
    "Small neural network": lambda: MLPRegressor(hidden_layer_sizes=(16,), alpha=30, early_stopping=True, max_iter=600, random_state=0),
    "Big neural network, stopped early": lambda: MLPRegressor(hidden_layer_sizes=BIG, alpha=1, early_stopping=True, max_iter=600, random_state=0),
    "Big neural network, fully trained": lambda: MLPRegressor(hidden_layer_sizes=BIG, max_iter=600, n_iter_no_change=20, random_state=0),
}


def inputs(data: Data, known: list[Purchase], asked: list[Purchase]) -> np.ndarray:
    """What a model sees about each shop and product. It sees only `known` sales, and never the
    one it has to guess."""
    shops, products = data.retailers.values(), data.products.values()
    choices = [sorted({getattr(shop, name) for shop in shops}) for name in ("segment", "outlet_type", "city", "state", "language")]
    categories = sorted({product.category for product in products})
    sales: dict[str, list[Purchase]] = {}
    for purchase in known:
        sales.setdefault(purchase.retailer_id, []).append(purchase)

    rows = []
    for purchase in asked:
        shop, product = data.retailers[purchase.retailer_id], data.products[purchase.sku]
        others = [p for p in sales.get(shop.id, []) if p.sku != product.sku]
        same = [p for p in others if data.products[p.sku].category == product.category]
        average = np.mean([p.monthly_average for p in others]) if others else 0
        his = (shop.segment, shop.outlet_type, shop.city, shop.state, shop.language)
        rows.append([
            *(value == choice for value, options in zip(his, choices) for choice in options),
            *(product.sku == sku for sku in data.products),
            *(product.category == category for category in categories),
            np.log(shop.monthly_sales_inr), np.log(shop.typical_order_inr), shop.order_every_days,
            np.log(product.price_inr), any(brand in product.name for brand in shop.preferred_brands),
            average, np.mean([p.monthly_average for p in same]) if same else average,
        ])
    return np.array(rows, dtype=float)


def main() -> None:
    warnings.simplefilter("ignore", ConvergenceWarning)
    data = load()
    cases = [purchase for bought in data.purchases.values() for purchase in bought]
    sold = np.array([case.monthly_average for case in cases], dtype=float)
    # Misses are counted in pieces for one order, because that is what the shopkeeper would feel.
    per_order = np.array([data.retailers[case.retailer_id].order_every_days / DAYS_IN_MONTH for case in cases])
    new = {name: np.zeros(len(cases)) for name in ("Our rule", *MODELS)}
    seen: dict[str, list[float]] = {name: [] for name in MODELS}

    for learn, test in KFold(10, shuffle=True, random_state=0).split(cases):
        known, asked = [cases[i] for i in learn], [cases[i] for i in test]
        visible = replace(data, purchases={shop: [p for p in known if p.retailer_id == shop] for shop in data.retailers})
        rule = {shop.id: similar_shops_sell(visible, shop) for shop in data.retailers.values()}
        new["Our rule"][test] = [rule[case.retailer_id][case.sku] for case in asked]

        x, x_test = inputs(data, known, known), inputs(data, known, asked)
        middle, spread = x.mean(axis=0), x.std(axis=0) + 1e-9
        x, x_test = (x - middle) / spread, (x_test - middle) / spread
        for name, make in MODELS.items():
            model = make().fit(x, sold[learn] / 10)  # networks learn better from small numbers
            new[name][test] = model.predict(x_test) * 10
            seen[name].append(np.mean(np.abs(model.predict(x) * 10 - sold[learn]) * per_order[learn]))

    print(f"{len(cases)} known cases. Average miss, in pieces for one order:")
    print(f"{'':36}{'new cases':>10}{'cases it learned from':>24}")
    for name, guesses in new.items():
        learned = f"{np.mean(seen[name]):.2f}" if name in seen else "-"
        print(f"{name:36}{np.mean(np.abs(guesses - sold) * per_order):>10.2f}{learned:>24}")


if __name__ == "__main__":
    main()
