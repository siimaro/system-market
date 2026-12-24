from datetime import date, timedelta
from decimal import Decimal
import re

from django.contrib.auth import get_user_model
from django.utils import timezone
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from django.urls import reverse

from .models import (
    Account,
    Category,
    Customer,
    Quotation,
    CustomerDailyPlan,
    CustomerPayment,
    Expense,
    Payment,
    Product,
    ProductSaleUnit,
    ProductStockSize,
    Purchase,
    PurchaseItem,
    Sale,
    SaleItem,
    Shift,
    StockBatch,
    SupplierProduct,
    SupplierReceipt,
    Subcategory,
    Supplier,
)


def login_as_owner(client):
    user = get_user_model().objects.create_user(
        username="owner",
        password="test-pass",
        is_staff=True,
        is_superuser=True,
    )
    client.force_login(user)
    return user


def stock_sizes_post(labels):
    data = {
        "stock_sizes-TOTAL_FORMS": str(len(labels)),
        "stock_sizes-INITIAL_FORMS": "0",
        "stock_sizes-MIN_NUM_FORMS": "0",
        "stock_sizes-MAX_NUM_FORMS": "1000",
    }
    for index, label in enumerate(labels):
        data[f"stock_sizes-{index}-id"] = ""
        data[f"stock_sizes-{index}-label"] = label
    return data


def sale_units_post(quantities, existing_ids=()):
    data = {
        "sale_units-TOTAL_FORMS": str(len(quantities)),
        "sale_units-INITIAL_FORMS": str(len(existing_ids)),
        "sale_units-MIN_NUM_FORMS": "0",
        "sale_units-MAX_NUM_FORMS": "1000",
    }
    for index, quantity in enumerate(quantities):
        data[f"sale_units-{index}-quantity"] = quantity
        data[f"sale_units-{index}-id"] = (
            existing_ids[index] if index < len(existing_ids) else ""
        )
    return data


class CatalogTests(TestCase):
    def setUp(self):
        login_as_owner(self.client)

    def test_each_product_can_use_its_own_unit(self):
        food = Category.objects.create(name="Food")
        grocery = Subcategory.objects.create(category=food, name="Grocery")
        sugar = Product.objects.create(
            name="Sugar",
            category=food,
            subcategory=grocery,
            stock_unit="kg",
            package_unit="Bag",
            package_content=Decimal("25"),
            cost_price=Decimal("0.80"),
            selling_price=Decimal("1.20"),
        )
        cleaning = Category.objects.create(name="Cleaning")
        liquids = Subcategory.objects.create(category=cleaning, name="Liquids")
        oil = Product.objects.create(
            name="Oil",
            category=cleaning,
            subcategory=liquids,
            stock_unit="L",
            package_unit="Bottle",
            package_content=Decimal("5"),
            cost_price=Decimal("1.50"),
            selling_price=Decimal("2.00"),
        )
        shampoo = Product.objects.create(
            name="Shampoo",
            category=cleaning,
            subcategory=liquids,
            stock_unit="liter",
            package_unit="Bottle",
            package_content=Decimal("5"),
            cost_price=Decimal("1.25"),
            selling_price=Decimal("2.50"),
        )

        self.assertEqual(sugar.package_equation(), "1 Bag = 25 kg")
        self.assertEqual(oil.package_equation(), "1 Bottle = 5 L")
        self.assertEqual(shampoo.package_equation(), "1 Bottle = 5 liter")
        self.assertFalse(any(field.name == "expiry_date" for field in Product._meta.fields))

    def test_subcategory_must_belong_to_the_selected_category(self):
        food = Category.objects.create(name="Food")
        drinks = Category.objects.create(name="Drinks")
        grocery = Subcategory.objects.create(category=food, name="Grocery")
        with self.assertRaises(ValidationError):
            Product.objects.create(
                name="Water",
                category=drinks,
                subcategory=grocery,
                stock_unit="pcs",
                package_unit="Carton",
                package_content=Decimal("12"),
                cost_price=Decimal("0.20"),
                selling_price=Decimal("0.40"),
            )

    def test_pages_can_create_a_liter_product(self):
        self.client.post(reverse("kayd_store:category_create"), {"name": "Cleaning"})
        category = Category.objects.get(name="Cleaning")
        self.client.post(
            reverse("kayd_store:subcategory_create"),
            {"category": category.pk, "name": "Liquids"},
        )
        subcategory = Subcategory.objects.get(name="Liquids")
        form_page = self.client.get(reverse("kayd_store:product_create"))
        self.assertContains(form_page, 'value="category"')
        self.assertContains(form_page, ">New / Cusub<")
        self.assertContains(form_page, "Brand / Sumadda")
        self.assertContains(form_page, "1 package = … unit")
        self.assertNotContains(form_page, "expiry")
        self.assertNotContains(form_page, "Qayb-hoosaad")

        response = self.client.post(
            reverse("kayd_store:product_create"),
            {
                "name": "Shampoo",
                "category": category.pk,
                "subcategory": subcategory.pk,
                "stock_unit": "L",
                "package_unit": "Bottle",
                "package_content": "5",
                **sale_units_post(["5"]),
            },
        )
        self.assertRedirects(response, reverse("kayd_store:product_list"))
        page = self.client.get(reverse("kayd_store:product_list"))
        self.assertContains(page, "Shampoo")
        self.assertContains(page, "1 Bottle = 5 L")
        self.assertContains(page, "Categories")
        self.assertContains(page, "Subcategories")

        product = Product.objects.get(name="Shampoo")
        self.assertEqual(product.cost_price, Decimal("0.00"))
        self.assertEqual(product.selling_price, Decimal("0.00"))
        sale_unit = product.sale_units.get()
        edit = self.client.post(
            reverse("kayd_store:product_edit", args=[product.pk]),
            {
                "name": "Shampoo",
                "category": category.pk,
                "subcategory": subcategory.pk,
                "stock_unit": "L",
                "package_unit": "Bottle",
                "package_content": "5",
                **sale_units_post(["5"], [sale_unit.pk]),
            },
        )
        self.assertRedirects(edit, reverse("kayd_store:product_list"))
        product.refresh_from_db()
        self.assertEqual(product.selling_price, Decimal("0.00"))
        self.assertEqual(product.package_equation(), "1 Bottle = 5 L")

    def test_missing_category_can_be_created_from_the_product_form(self):
        response = self.client.post(
            reverse("kayd_store:product_create"),
            {
                "create": "category",
                "new_category": "Drinks",
                "name": "Water",
                "stock_unit": "L",
                "package_unit": "Bottle",
                "package_content": "1",
                "cost_price": "0.50",
                "selling_price": "1.00",
                **sale_units_post(["1"]),
            },
        )
        self.assertEqual(response.status_code, 200)
        category = Category.objects.get(name="Drinks")
        self.assertFalse(Product.objects.filter(name="Water").exists())
        self.assertContains(response, "Category saved.")
        self.assertContains(response, f'value="{category.pk}" selected')
        self.assertNotContains(response, "This field is required.")

        response = self.client.post(
            reverse("kayd_store:product_create"),
            {
                "create": "subcategory",
                "new_subcategory": "Water",
                "category": category.pk,
                "name": "Water",
                "stock_unit": "L",
                "package_unit": "Bottle",
                "package_content": "1",
                "cost_price": "0.50",
                "selling_price": "1.00",
                **sale_units_post(["1"]),
            },
        )
        self.assertEqual(response.status_code, 200)
        self.assertTrue(
            Subcategory.objects.filter(category=category, name="Water").exists()
        )
        self.assertFalse(Product.objects.filter(name="Water").exists())

    def test_sugar_can_register_the_quantities_it_is_sold_in(self):
        food = Category.objects.create(name="Food")
        grocery = Subcategory.objects.create(category=food, name="Grocery")
        response = self.client.post(
            reverse("kayd_store:product_create"),
            {
                "name": "Sugar",
                "category": food.pk,
                "subcategory": grocery.pk,
                "stock_unit": "kg",
                "package_unit": "Bag",
                "package_content": "50",
                "buy_cost": "50",
                "selling_price": "1.20",
                **sale_units_post(["50", "25", "12.5"]),
            },
        )
        self.assertRedirects(response, reverse("kayd_store:product_list"))
        product = Product.objects.get(name="Sugar")
        self.assertEqual(product.buy_cost, Decimal("50.00"))
        self.assertEqual(product.selling_price, Decimal("1.20"))
        self.assertEqual(product.cost_price, Decimal("1.00"))
        self.assertEqual(
            [unit.quantity for unit in product.sale_units.all()],
            [Decimal("50.000"), Decimal("25.000"), Decimal("12.500")],
        )
        page = self.client.get(reverse("kayd_store:product_list"))
        self.assertContains(page, "50 kg, 25 kg, 12.5 kg")

        rejected = self.client.post(
            reverse("kayd_store:product_create"),
            {
                "name": "Rice",
                "category": food.pk,
                "subcategory": grocery.pk,
                "stock_unit": "kg",
                "package_unit": "Bag",
                "package_content": "50",
                "cost_price": "0.70",
                "selling_price": "1.00",
                **sale_units_post(["25", "25"]),
            },
        )
        self.assertEqual(rejected.status_code, 200)
        self.assertContains(rejected, "Please correct the duplicate data for quantity.")
        self.assertFalse(Product.objects.filter(name="Rice").exists())

    def test_a_product_can_list_sizes_and_a_purchase_stocks_the_one_you_pick(self):
        drinks = Category.objects.create(name="Drinks")
        created = self.client.post(
            reverse("kayd_store:product_create"),
            {
                "name": "Saliid",
                "category": drinks.pk,
                "stock_unit": "pcs",
                "package_unit": "Carton",
                "package_content": "12",
                "buy_cost": "24",
                "selling_price": "3",
                **sale_units_post(["1"]),
                **stock_sizes_post(["2L", "5L", "7L", ""]),
            },
        )
        self.assertRedirects(created, reverse("kayd_store:product_list"))
        product = Product.objects.get(name="Saliid")
        self.assertEqual(
            list(product.stock_sizes.values_list("label", flat=True)),
            ["2L", "5L", "7L"],
        )
        page = self.client.get(reverse("kayd_store:product_list"))
        self.assertContains(page, "2L")
        self.assertContains(page, "5L")
        self.assertContains(page, "0 pcs")
        second = self.client.post(
            reverse("kayd_store:product_create"),
            {
                "name": "Saliid",
                "category": drinks.pk,
                "brand": "Sunrise",
                "stock_unit": "pcs",
                "package_unit": "Carton",
                "package_content": "12",
                "selling_price": "4",
                **sale_units_post(["1"]),
                **stock_sizes_post(["5L", "10L"]),
                "stock_sizes-0-selling_price": "8",
                "stock_sizes-1-selling_price": "14",
            },
        )
        self.assertRedirects(second, reverse("kayd_store:product_list"))
        sunrise = Product.objects.get(name="Saliid", brand="Sunrise")
        self.assertEqual(sunrise.stock_sizes.get(label="5L").selling_price, Decimal("8.00"))
        self.assertEqual(sunrise.stock_sizes.get(label="10L").selling_price, Decimal("14.00"))
        Product.objects.filter(brand="Sunrise").delete()

        supplier = Supplier.objects.create(name="Oil Co", phone="610000111")
        self.client.post(
            reverse("kayd_store:purchase_create"),
            {
                "supplier": supplier.pk,
                "purchase_date": "2026-10-10",
                "notes": "",
                **purchase_items_post(product, "1", "Carton"),
            },
        )
        purchase = Purchase.objects.get()
        item = purchase.items.get()
        bill = self.client.get(reverse("kayd_store:purchase_detail", args=[purchase.pk]))
        self.assertContains(bill, "Accept in Inventory")
        self.assertNotContains(bill, "Cabbirka aad soo iibsanayso")
        detail = self.client.get(reverse("kayd_store:inventory_accept", args=[purchase.pk]))
        self.assertContains(detail, "Cabbirka aad soo iibsanayso")
        self.assertContains(detail, "Qiimaha layga siiyo")
        self.assertContains(detail, "Inta ku dhex jirta")
        self.assertContains(detail, "5L")
        plain = self.client.post(
            reverse("kayd_store:purchase_receive", args=[purchase.pk]),
            {f"receive-{item.pk}": "1"},
        )
        self.assertRedirects(plain, reverse("kayd_store:inventory_list"))
        product.refresh_from_db()
        self.assertEqual(product.stock_on_hand, Decimal("12"))
        self.assertEqual(product.buy_cost, Decimal("24.00"))
        self.assertEqual(product.selling_price, Decimal("3.00"))
        self.assertEqual(product.stock_sizes.get(label="5L").stock_on_hand, Decimal("0"))

        self.client.post(
            reverse("kayd_store:purchase_create"),
            {
                "supplier": supplier.pk,
                "purchase_date": "2026-10-10",
                "notes": "",
                **purchase_items_post(product, "1", "Carton"),
            },
        )
        purchase = Purchase.objects.order_by("-id").first()
        item = purchase.items.get()
        size = product.stock_sizes.get(label="5L")
        received = self.client.post(
            reverse("kayd_store:purchase_receive", args=[purchase.pk]),
            {
                f"receive-{item.pk}": "1",
                f"cost-{item.pk}": "24.00",
                f"sell-{item.pk}": "3.00",
                f"stock-size-{item.pk}": size.pk,
                "pay_amount": "0",
            },
        )
        self.assertRedirects(received, reverse("kayd_store:inventory_list"))
        product.refresh_from_db()
        size.refresh_from_db()
        self.assertEqual(product.stock_on_hand, Decimal("24"))
        self.assertEqual(size.stock_on_hand, Decimal("12"))
        self.assertEqual(product.stock_sizes.get(label="2L").stock_on_hand, Decimal("0"))
        item.refresh_from_db()
        self.assertEqual(item.stock_size, size)
        stock_page = self.client.get(reverse("kayd_store:inventory_list"))
        self.assertContains(stock_page, "5L")
        self.assertContains(stock_page, "2L")
        self.assertContains(stock_page, "12")
        stock_detail = self.client.get(reverse("kayd_store:inventory_detail", args=[product.pk]))
        self.assertContains(stock_detail, "5L")
        self.assertContains(stock_detail, "12 pcs")
        self.assertContains(stock_detail, "2L")

        self.client.get(reverse("kayd_store:account_list"))
        cash = Account.objects.get(name="Cash")
        open_test_shift(self.client)
        form_page = self.client.get(reverse("kayd_store:pos"))
        self.assertContains(form_page, "5L")
        skipped = self.client.post(
            reverse("kayd_store:pos"),
            {
                "account": cash.pk,
                "sale_date": "2026-10-10",
                "notes": "",
                "amount_paid": "6",
                f"pay-{cash.pk}": "6",
                "charge_token": pos_charge_token(form_page),
                **sale_items_post(product, "1", "2", "3"),
            },
        )
        self.assertEqual(skipped.status_code, 200)
        self.assertContains(skipped, "Choose the size of Saliid")
        self.assertFalse(Sale.objects.exists())
        size.refresh_from_db()
        self.assertEqual(size.stock_on_hand, Decimal("12"))

        form_page = self.client.get(reverse("kayd_store:pos"))
        charged = self.client.post(
            reverse("kayd_store:pos"),
            {
                "account": cash.pk,
                "sale_date": "2026-10-10",
                "notes": "",
                "amount_paid": "6",
                f"pay-{cash.pk}": "6",
                "charge_token": pos_charge_token(form_page),
                **sale_items_post(product, "1", "2", "3", stock_size=size.pk),
            },
        )
        sale = Sale.objects.get()
        self.assertRedirects(charged, f"{reverse('kayd_store:pos')}?print={sale.pk}")
        product.refresh_from_db()
        size.refresh_from_db()
        self.assertEqual(product.stock_on_hand, Decimal("22"))
        self.assertEqual(size.stock_on_hand, Decimal("10"))
        self.assertEqual(sale.items.get().sold_label(), "5L · 2 × 1 pcs")
        self.client.post(reverse("kayd_store:pos_delete", args=[sale.pk]))
        size.refresh_from_db()
        product.refresh_from_db()
        self.assertEqual(size.stock_on_hand, Decimal("12"))
        self.assertEqual(product.stock_on_hand, Decimal("24"))


class SupplierTests(TestCase):
    def setUp(self):
        login_as_owner(self.client)

    def test_shop_has_only_three_accounts_and_suppliers_are_separate(self):
        page = self.client.get(reverse("kayd_store:account_list"))
        self.assertContains(page, "Saad")
        self.assertContains(page, "eDahab")
        self.assertContains(page, "Cash")
        self.assertNotContains(page, "Add supplier")
        self.assertEqual(
            list(Account.objects.order_by("name").values_list("name", flat=True)),
            ["Cash", "Saad", "eDahab"],
        )

        created = self.client.post(
            reverse("kayd_store:supplier_create"),
            {
                "name": "ABC Supplier",
                "phone": "610000000",
                "address": "Hargeisa",
                "email": "",
                "notes": "",
                "opening_balance": "0.00",
            },
        )
        self.assertRedirects(created, reverse("kayd_store:supplier_list"))
        self.assertTrue(Supplier.objects.filter(name="ABC Supplier").exists())
        self.assertEqual(Account.objects.count(), 3)

        cash = Account.objects.get(name="Cash")
        self.assertEqual(cash.total_paid, Decimal("0.00"))
        account = self.client.get(reverse("kayd_store:account_detail", args=[cash.pk]))
        self.assertContains(account, "Cash")
        self.assertContains(account, "$0.00")
        self.assertContains(account, "No payments yet.")

    def test_supplier_receipt_can_be_uploaded_for_a_payment_or_stock(self):
        food = Category.objects.create(name="Food")
        sugar = Product.objects.create(
            name="Sugar",
            category=food,
            stock_unit="kg",
            package_unit="Bag",
            package_content=Decimal("25"),
            cost_price=Decimal("0.80"),
            selling_price=Decimal("1.20"),
        )
        self.client.get(reverse("kayd_store:account_list"))
        cash = Account.objects.get(name="Cash")
        supplier = Supplier.objects.create(name="ABC Supplier")
        purchase = Purchase.objects.create(supplier=supplier, purchase_date="2026-09-26")
        PurchaseItem.objects.create(
            purchase=purchase,
            product=sugar,
            quantity=Decimal("10"),
            unit="kg",
            unit_cost=Decimal("1.00"),
            sell_price=Decimal("1.20"),
            stock_unit="kg",
            package_unit="Bag",
            package_content=Decimal("25"),
            received_quantity=Decimal("10"),
        )
        purchase.refresh_total()
        payment = Payment.objects.create(
            account=cash,
            supplier=supplier,
            purchase=purchase,
            amount=Decimal("5.00"),
        )
        page = self.client.get(reverse("kayd_store:supplier_account", args=[supplier.pk]))
        self.assertContains(page, "Upload receipt")
        self.assertContains(page, "Money I paid")
        self.assertContains(page, "Goods on hand")

        rejected = self.client.post(
            reverse("kayd_store:supplier_account", args=[supplier.pk]),
            {
                "kind": "payment",
                "payment": payment.pk,
                "file": SimpleUploadedFile("note.txt", b"not a receipt", content_type="text/plain"),
            },
        )
        self.assertEqual(rejected.status_code, 200)
        self.assertContains(rejected, "Upload a photo")
        self.assertFalse(SupplierReceipt.objects.exists())

        paid = self.client.post(
            reverse("kayd_store:supplier_account", args=[supplier.pk]),
            {
                "kind": "payment",
                "payment": payment.pk,
                "file": SimpleUploadedFile("bill.pdf", b"%PDF-1.4 receipt", content_type="application/pdf"),
            },
        )
        self.assertRedirects(paid, reverse("kayd_store:supplier_account", args=[supplier.pk]))
        payment_receipt = SupplierReceipt.objects.get(kind=SupplierReceipt.PAYMENT)
        self.assertEqual(payment_receipt.payment_id, payment.pk)
        self.assertIsNone(payment_receipt.purchase_id)

        stocked = self.client.post(
            reverse("kayd_store:supplier_account", args=[supplier.pk]),
            {
                "kind": "stock",
                "purchase": purchase.pk,
                "file": SimpleUploadedFile("goods.png", b"\x89PNG\r\n", content_type="image/png"),
            },
        )
        self.assertRedirects(stocked, reverse("kayd_store:supplier_account", args=[supplier.pk]))
        stock_receipt = SupplierReceipt.objects.get(kind=SupplierReceipt.STOCK)
        self.assertEqual(stock_receipt.purchase_id, purchase.pk)
        shown = self.client.get(reverse("kayd_store:supplier_account", args=[supplier.pk]))
        self.assertContains(shown, payment_receipt.file.url)
        self.assertContains(shown, stock_receipt.file.url)

    def test_supplier_form_saves_opening_balance_into_what_we_owe(self):
        page = self.client.get(reverse("kayd_store:supplier_create"))
        self.assertContains(page, "Opening balance")
        self.assertContains(page, 'name="opening_balance"')

        created = self.client.post(
            reverse("kayd_store:supplier_create"),
            {
                "name": "Old Book Supplier",
                "phone": "",
                "address": "",
                "email": "",
                "notes": "",
                "opening_balance": "40.50",
            },
        )
        self.assertRedirects(created, reverse("kayd_store:supplier_list"))
        supplier = Supplier.objects.get(name="Old Book Supplier")
        self.assertEqual(supplier.opening_balance, Decimal("40.50"))
        self.assertEqual(supplier.current_balance, Decimal("40.50"))

        account = self.client.get(reverse("kayd_store:supplier_account", args=[supplier.pk]))
        self.assertContains(account, "Opening balance")
        self.assertContains(account, "$40.50")
        statement = self.client.get(reverse("kayd_store:supplier_statement", args=[supplier.pk]))
        self.assertContains(statement, "Opening balance")
        self.assertContains(statement, "40.50")


def purchase_items_post(product, quantity, unit, unit_cost=None, sell_price=None):
    return {
        "items-TOTAL_FORMS": "1",
        "items-INITIAL_FORMS": "0",
        "items-MIN_NUM_FORMS": "0",
        "items-MAX_NUM_FORMS": "1000",
        "items-0-id": "",
        "items-0-product": product.pk,
        "items-0-quantity": quantity,
        "items-0-unit": unit,
    }


class PurchaseTests(TestCase):
    def setUp(self):
        login_as_owner(self.client)
        food = Category.objects.create(name="Food")
        grocery = Subcategory.objects.create(category=food, name="Grocery")
        self.sugar = Product.objects.create(
            name="Sugar",
            category=food,
            subcategory=grocery,
            stock_unit="kg",
            package_unit="Bag",
            package_content=Decimal("50"),
            cost_price=Decimal("0.80"),
            selling_price=Decimal("1.20"),
        )
        self.client.get(reverse("kayd_store:account_list"))
        self.cash = Account.objects.get(name="Cash")
        self.supplier = Supplier.objects.create(name="ABC Supplier")

    def test_ordered_purchase_keeps_its_dollar_price_until_received(self):
        form_page = self.client.get(reverse("kayd_store:purchase_create"))
        self.assertContains(form_page, "Choose a supplier")
        self.assertContains(form_page, 'placeholder="Quantity"')
        self.assertNotContains(form_page, 'placeholder="Cost"')
        self.assertNotContains(form_page, 'placeholder="Sell"')

        response = self.client.post(
            reverse("kayd_store:purchase_create"),
            {
                "supplier": self.supplier.pk,
                "purchase_date": "2026-09-23",
                "notes": "Sugar order",
                "amount_paid_now": "20.00",
                "pay_account": self.cash.pk,
                **purchase_items_post(self.sugar, "50", "kg"),
            },
        )
        purchase = Purchase.objects.get()
        self.assertRedirects(response, reverse("kayd_store:purchase_detail", args=[purchase.pk]))
        self.assertEqual(purchase.status, Purchase.ORDERED)
        self.assertEqual(purchase.supplier, self.supplier)
        self.assertEqual(purchase.total, Decimal("0.00"))
        self.assertEqual(purchase.amount_paid, Decimal("20.00"))
        self.sugar.refresh_from_db()
        self.assertEqual(self.sugar.stock_on_hand, Decimal("0"))
        self.assertEqual(self.cash.total_paid, Decimal("20.00"))

        self.sugar.cost_price = Decimal("9.99")
        self.sugar.selling_price = Decimal("9.99")
        self.sugar.save()
        item = purchase.items.get()
        item.refresh_from_db()
        self.assertEqual(item.unit_cost, Decimal("0.00"))
        self.assertEqual(item.sell_price, Decimal("0.00"))

        received = self.client.post(
            reverse("kayd_store:purchase_receive", args=[purchase.pk]),
            {
                f"receive-{item.pk}": "50",
                f"cost-{item.pk}": "0.80",
                f"sell-{item.pk}": "1.25",
            },
        )
        self.assertRedirects(received, reverse("kayd_store:inventory_list"))
        purchase.refresh_from_db()
        item.refresh_from_db()
        self.sugar.refresh_from_db()
        self.cash.refresh_from_db()
        self.supplier.refresh_from_db()
        self.assertEqual(purchase.status, Purchase.RECEIVED)
        self.assertEqual(item.received_quantity, Decimal("50"))
        self.assertEqual(purchase.total, Decimal("40.00"))
        self.assertEqual(self.sugar.stock_on_hand, Decimal("50"))
        self.assertEqual(self.sugar.cost_price, Decimal("0.80"))
        self.assertEqual(self.sugar.selling_price, Decimal("1.25"))
        self.assertEqual(self.cash.total_paid, Decimal("20.00"))
        self.assertEqual(self.supplier.current_balance, Decimal("20.00"))
        inventory = self.client.get(reverse("kayd_store:inventory_list"))
        self.assertContains(inventory, "50 kg")
        stock = self.client.get(reverse("kayd_store:inventory_detail", args=[self.sugar.pk]))
        self.assertContains(stock, "50 kg")
        self.assertContains(stock, "ABC Supplier")

        pay_rest = self.client.post(
            reverse("kayd_store:purchase_pay", args=[purchase.pk]),
            {"account": self.cash.pk, "pay_amount": "20.00"},
        )
        self.assertRedirects(pay_rest, reverse("kayd_store:purchase_detail", args=[purchase.pk]))
        purchase.refresh_from_db()
        self.cash.refresh_from_db()
        self.supplier.refresh_from_db()
        self.assertEqual(purchase.balance, Decimal("0.00"))
        self.assertEqual(self.cash.total_paid, Decimal("40.00"))
        self.assertEqual(self.supplier.current_balance, Decimal("0.00"))

        again = self.client.post(
            reverse("kayd_store:purchase_receive", args=[purchase.pk]),
            {
                f"receive-{item.pk}": "1",
                f"cost-{item.pk}": "0.80",
                f"sell-{item.pk}": "1.25",
            },
        )
        self.assertRedirects(again, reverse("kayd_store:inventory_accept", args=[purchase.pk]))
        self.sugar.refresh_from_db()
        self.cash.refresh_from_db()
        self.assertEqual(self.sugar.stock_on_hand, Decimal("50"))
        self.assertEqual(self.cash.total_paid, Decimal("40.00"))

    def test_partial_receive_pays_and_adds_only_what_arrived(self):
        self.client.post(
            reverse("kayd_store:purchase_create"),
            {
                "supplier": self.supplier.pk,
                "purchase_date": "2026-09-23",
                "notes": "",
                **purchase_items_post(self.sugar, "2", "Bag"),
            },
        )
        purchase = Purchase.objects.get()
        item = purchase.items.get()
        self.client.post(
            reverse("kayd_store:purchase_receive", args=[purchase.pk]),
            {
                f"receive-{item.pk}": "1",
                f"cost-{item.pk}": "40.00",
                f"sell-{item.pk}": "1.20",
                "account": self.cash.pk,
                "pay_amount": "40.00",
            },
        )
        purchase.refresh_from_db()
        self.sugar.refresh_from_db()
        self.cash.refresh_from_db()
        self.assertEqual(purchase.status, Purchase.PARTIALLY_RECEIVED)
        self.assertEqual(self.sugar.stock_on_hand, Decimal("50"))
        self.assertEqual(self.sugar.cost_price, Decimal("0.80"))
        self.assertEqual(self.sugar.selling_price, Decimal("1.20"))
        self.assertEqual(self.cash.total_paid, Decimal("40.00"))
        self.assertEqual(purchase.total, Decimal("80.00"))
        self.assertEqual(purchase.balance, Decimal("40.00"))
        inventory = self.client.get(reverse("kayd_store:inventory_detail", args=[self.sugar.pk]))
        self.assertContains(inventory, "50 kg")
        self.assertContains(inventory, "Bag")

    def test_package_line_uses_the_posted_package_cost(self):
        self.client.post(
            reverse("kayd_store:purchase_create"),
            {
                "supplier": self.supplier.pk,
                "purchase_date": "2026-09-23",
                "notes": "",
                **purchase_items_post(self.sugar, "2", "Bag"),
            },
        )
        purchase = Purchase.objects.get()
        item = purchase.items.get()
        self.assertEqual(item.unit, "Bag")
        self.assertEqual(item.line_total, Decimal("0.00"))
        self.assertEqual(self.sugar.stock_on_hand, Decimal("0"))
        self.client.post(
            reverse("kayd_store:purchase_receive", args=[purchase.pk]),
            {
                f"receive-{item.pk}": "2",
                f"cost-{item.pk}": "40.00",
                f"sell-{item.pk}": "1.20",
            },
        )
        item.refresh_from_db()
        purchase.refresh_from_db()
        self.assertEqual(item.line_total, Decimal("80.00"))
        self.assertEqual(purchase.total, Decimal("80.00"))

    def test_confirm_updates_a_sell_size_price_and_can_skip_payment(self):
        ProductSaleUnit.objects.create(
            product=self.sugar, quantity=Decimal("25"), selling_price=Decimal("30")
        )
        ProductSaleUnit.objects.create(
            product=self.sugar, quantity=Decimal("12.5"), selling_price=Decimal("15")
        )
        self.client.post(
            reverse("kayd_store:purchase_create"),
            {
                "supplier": self.supplier.pk,
                "purchase_date": "2026-09-23",
                "notes": "",
                **purchase_items_post(self.sugar, "1", "Bag"),
            },
        )
        purchase = Purchase.objects.get()
        item = purchase.items.get()
        bill = self.client.get(reverse("kayd_store:purchase_detail", args=[purchase.pk]))
        self.assertContains(bill, "Accept in Inventory")
        self.assertNotContains(bill, "size-price-")
        page = self.client.get(reverse("kayd_store:inventory_accept", args=[purchase.pk]))
        self.assertContains(page, 'name="size-price-%s-25"' % item.pk)
        self.assertNotContains(page, "Amount paid now")
        received = self.client.post(
            reverse("kayd_store:purchase_receive", args=[purchase.pk]),
            {
                f"receive-{item.pk}": "1",
                f"cost-{item.pk}": "40.00",
                f"sell-{item.pk}": "1.20",
                f"size-price-{item.pk}-25": "32",
                "pay_amount": "0",
            },
        )
        self.assertRedirects(received, reverse("kayd_store:inventory_list"))
        self.sugar.refresh_from_db()
        self.cash.refresh_from_db()
        sizes = {unit.quantity: unit.selling_price for unit in self.sugar.sale_units.all()}
        self.assertEqual(sizes[Decimal("25")], Decimal("32.00"))
        self.assertEqual(sizes[Decimal("12.5")], Decimal("15.00"))
        self.assertEqual(self.sugar.selling_price, Decimal("1.20"))
        self.assertEqual(self.sugar.buy_cost, Decimal("40.00"))
        self.assertEqual(self.cash.total_paid, Decimal("0.00"))

    def test_unknown_unit_is_rejected(self):
        response = self.client.post(
            reverse("kayd_store:purchase_create"),
            {
                "supplier": self.supplier.pk,
                "purchase_date": "2026-09-23",
                "notes": "",
                **purchase_items_post(self.sugar, "1", "Carton"),
            },
        )
        self.assertEqual(response.status_code, 200)
        self.assertFalse(Purchase.objects.exists())

    def _order_and_receive(self, product, quantity, unit, expiry="", stock_size=""):
        self.client.post(
            reverse("kayd_store:purchase_create"),
            {
                "supplier": self.supplier.pk,
                "purchase_date": "2026-10-01",
                "notes": "",
                **purchase_items_post(product, quantity, unit),
            },
        )
        purchase = Purchase.objects.order_by("-pk").first()
        item = purchase.items.get()
        posted = {
            f"receive-{item.pk}": quantity,
            f"cost-{item.pk}": "40",
            f"sell-{item.pk}": "1.20",
        }
        if expiry:
            posted[f"expiry-{item.pk}"] = expiry
        if stock_size:
            posted[f"stock-size-{item.pk}"] = stock_size
        received = self.client.post(
            reverse("kayd_store:purchase_receive", args=[purchase.pk]),
            posted,
        )
        self.assertRedirects(received, reverse("kayd_store:inventory_list"))
        return purchase

    def test_each_expiry_keeps_its_own_quantity_and_the_soonest_sells_first(self):
        ProductSaleUnit.objects.create(
            product=self.sugar, quantity=Decimal("25"), selling_price=Decimal("30")
        )
        self._order_and_receive(self.sugar, "1", "Bag", "2027-06-01")
        self._order_and_receive(self.sugar, "1", "Bag", "2028-03-01")
        self.sugar.refresh_from_db()
        self.assertEqual(self.sugar.stock_on_hand, Decimal("100"))
        older = StockBatch.objects.get(expiry_date=date(2027, 6, 1))
        newer = StockBatch.objects.get(expiry_date=date(2028, 3, 1))
        self.assertEqual(older.quantity_left, Decimal("50"))
        self.assertEqual(newer.quantity_left, Decimal("50"))
        inventory = self.client.get(reverse("kayd_store:inventory_list"))
        self.assertContains(inventory, "2027-06-01")
        self.assertContains(inventory, "2028-03-01")
        detail = self.client.get(reverse("kayd_store:inventory_detail", args=[self.sugar.pk]))
        self.assertContains(detail, "By expiry / Taariikh kasta")
        self.assertContains(detail, "2027-06-01")
        self.assertContains(detail, "2028-03-01")

        open_test_shift(self.client)
        page = self.client.get(reverse("kayd_store:pos"))
        sold = self.client.post(
            reverse("kayd_store:pos"),
            {
                "account": self.cash.pk,
                "sale_date": "2026-10-16",
                "notes": "",
                "amount_paid": "30.00",
                f"pay-{self.cash.pk}": "30.00",
                "charge_token": pos_charge_token(page),
                **sale_items_post(self.sugar, "25", "1", "1.20"),
            },
        )
        self.assertEqual(sold.status_code, 302)
        older.refresh_from_db()
        newer.refresh_from_db()
        self.sugar.refresh_from_db()
        self.assertEqual(older.quantity_left, Decimal("25"))
        self.assertEqual(newer.quantity_left, Decimal("50"))
        self.assertEqual(self.sugar.stock_on_hand, Decimal("75"))

    def test_each_size_keeps_its_own_expiry_quantity(self):
        oil = Product.objects.create(
            name="Oil",
            category=self.sugar.category,
            subcategory=self.sugar.subcategory,
            stock_unit="pcs",
            package_unit="Carton",
            package_content=Decimal("12"),
            selling_price=Decimal("3"),
        )
        five = ProductStockSize.objects.create(product=oil, label="5L")
        two = ProductStockSize.objects.create(product=oil, label="2L")
        ProductSaleUnit.objects.create(product=oil, quantity=Decimal("1"), selling_price=Decimal("3"))
        waiting = self.client.post(
            reverse("kayd_store:purchase_create"),
            {
                "supplier": self.supplier.pk,
                "purchase_date": "2026-10-01",
                "notes": "",
                **purchase_items_post(oil, "1", "Carton"),
            },
        )
        purchase = Purchase.objects.order_by("-pk").first()
        self.assertRedirects(waiting, reverse("kayd_store:purchase_detail", args=[purchase.pk]))
        accept = self.client.get(reverse("kayd_store:inventory_accept", args=[purchase.pk]))
        self.assertContains(accept, "Taariikhda dhacaya")
        self.client.post(
            reverse("kayd_store:purchase_receive", args=[purchase.pk]),
            {
                f"receive-{purchase.items.get().pk}": "1",
                f"cost-{purchase.items.get().pk}": "40",
                f"sell-{purchase.items.get().pk}": "3",
                f"stock-size-{purchase.items.get().pk}": five.pk,
                f"expiry-{purchase.items.get().pk}": "2020-01-01",
            },
        )
        oil.refresh_from_db()
        self.assertEqual(oil.stock_on_hand, Decimal("0"))
        self.assertFalse(StockBatch.objects.filter(product=oil).exists())

        self._order_and_receive(oil, "1", "Carton", "2027-06-01", five.pk)
        self._order_and_receive(oil, "1", "Carton", "2028-03-01", five.pk)
        self._order_and_receive(oil, "1", "Carton", "2027-06-01", two.pk)
        self._order_and_receive(oil, "1", "Carton", "", five.pk)
        oil.refresh_from_db()
        five.refresh_from_db()
        two.refresh_from_db()
        self.assertEqual(oil.stock_on_hand, Decimal("48"))
        self.assertEqual(five.stock_on_hand, Decimal("36"))
        self.assertEqual(two.stock_on_hand, Decimal("12"))
        inventory = self.client.get(reverse("kayd_store:inventory_detail", args=[oil.pk]))
        self.assertContains(inventory, "2027-06-01")
        self.assertContains(inventory, "2028-03-01")
        self.assertContains(inventory, "Taariikh la'aan")
        older = StockBatch.objects.get(product=oil, stock_size=five, expiry_date=date(2027, 6, 1))
        newer = StockBatch.objects.get(product=oil, stock_size=five, expiry_date=date(2028, 3, 1))
        other = StockBatch.objects.get(product=oil, stock_size=two, expiry_date=date(2027, 6, 1))
        undated = StockBatch.objects.get(product=oil, stock_size=five, expiry_date=None)
        self.assertEqual(older.quantity_left, Decimal("12"))
        self.assertEqual(undated.quantity_left, Decimal("12"))

        open_test_shift(self.client)
        page = self.client.get(reverse("kayd_store:pos"))
        sold = self.client.post(
            reverse("kayd_store:pos"),
            {
                "account": self.cash.pk,
                "sale_date": "2026-10-16",
                "notes": "",
                "amount_paid": "3.00",
                f"pay-{self.cash.pk}": "3.00",
                "charge_token": pos_charge_token(page),
                **sale_items_post(oil, "1", "1", "3.00", five.pk),
            },
        )
        self.assertEqual(sold.status_code, 302)
        older.refresh_from_db()
        newer.refresh_from_db()
        other.refresh_from_db()
        undated.refresh_from_db()
        five.refresh_from_db()
        self.assertEqual(older.quantity_left, Decimal("11"))
        self.assertEqual(newer.quantity_left, Decimal("12"))
        self.assertEqual(other.quantity_left, Decimal("12"))
        self.assertEqual(undated.quantity_left, Decimal("12"))
        self.assertEqual(five.stock_on_hand, Decimal("35"))


def sale_items_post(product, quantity, count, unit_price, stock_size=""):
    data = {
        "items-TOTAL_FORMS": "1",
        "items-INITIAL_FORMS": "0",
        "items-MIN_NUM_FORMS": "0",
        "items-MAX_NUM_FORMS": "1000",
        "items-0-id": "",
        "items-0-product": product.pk,
        "items-0-quantity": quantity,
        "items-0-count": count,
        "items-0-unit_price": unit_price,
        "items-0-stock_size": stock_size,
    }
    return data


def open_test_shift(client, opening="0"):
    if Shift.objects.filter(status=Shift.OPEN).exists():
        return
    client.post(reverse("kayd_store:shift_open"), {"opening_cash": opening})


def pos_charge_token(response):
    match = re.search(
        r'name="charge_token"[^>]*value="([^"]+)"',
        response.content.decode(),
    )
    if match is None:
        match = re.search(
            r'value="([^"]+)"[^>]*name="charge_token"',
            response.content.decode(),
        )
    assert match is not None, "POS charge_token missing"
    return match.group(1)


class SaleTests(TestCase):
    def setUp(self):
        login_as_owner(self.client)
        food = Category.objects.create(name="Food")
        grocery = Subcategory.objects.create(category=food, name="Grocery")
        self.sugar = Product.objects.create(
            name="Sugar",
            category=food,
            subcategory=grocery,
            stock_unit="kg",
            package_unit="Bag",
            package_content=Decimal("50"),
            cost_price=Decimal("0.80"),
            selling_price=Decimal("1.20"),
        )
        ProductSaleUnit.objects.create(product=self.sugar, quantity=Decimal("50"))
        ProductSaleUnit.objects.create(product=self.sugar, quantity=Decimal("25"))
        ProductSaleUnit.objects.create(product=self.sugar, quantity=Decimal("12.5"))
        self.sugar.stock_on_hand = Decimal("50")
        self.sugar.save()
        self.client.get(reverse("kayd_store:account_list"))
        self.cash = Account.objects.get(name="Cash")
        open_test_shift(self.client)

    def test_sale_reduces_stock_and_puts_dollars_in_the_account(self):
        form_page = self.client.get(reverse("kayd_store:pos"))
        self.assertContains(form_page, "POS")
        self.assertContains(form_page, "Charge")
        self.assertContains(form_page, 'class="pos-actions"')
        self.assertContains(form_page, 'id="pos-hold"')
        self.assertContains(form_page, 'type="button" class="secondary" id="pos-print"')
        self.assertContains(form_page, "Print does not charge")
        self.assertContains(form_page, "Sugar")
        self.assertContains(form_page, "25 kg")
        self.assertContains(form_page, "Cash")
        self.assertNotContains(form_page, "Add sale")
        token = pos_charge_token(form_page)

        response = self.client.post(
            reverse("kayd_store:pos"),
            {
                "account": self.cash.pk,
                "sale_date": "2026-09-23",
                "notes": "",
                "amount_paid": "60",
                f"pay-{self.cash.pk}": "60",
                "charge_token": token,
                **sale_items_post(self.sugar, "25", "2", "1.20"),
            },
        )
        sale = Sale.objects.get()
        pos_print = f"{reverse('kayd_store:pos')}?print={sale.pk}"
        self.assertRedirects(response, pos_print)
        self.assertEqual(sale.total, Decimal("60.00"))
        self.assertEqual(sale.account, self.cash)
        item = sale.items.get()
        self.assertEqual(item.unit_price, Decimal("1.20"))
        self.assertEqual(item.stock_taken, Decimal("50.000"))
        self.sugar.refresh_from_db()
        self.cash.refresh_from_db()
        self.assertEqual(self.sugar.stock_on_hand, Decimal("0"))
        self.assertEqual(self.cash.total_received, Decimal("60.00"))
        self.assertEqual(self.cash.total_paid, Decimal("0.00"))
        self.assertEqual(self.cash.balance, Decimal("60.00"))

        self.sugar.selling_price = Decimal("9.99")
        self.sugar.save()
        item.refresh_from_db()
        self.assertEqual(item.unit_price, Decimal("1.20"))

        detail = self.client.get(reverse("kayd_store:pos_detail", args=[sale.pk]))
        self.assertContains(detail, "2 × 25 kg")
        self.assertContains(detail, "$60.00")
        inventory = self.client.get(reverse("kayd_store:inventory_detail", args=[self.sugar.pk]))
        self.assertContains(inventory, "0 kg")
        self.assertContains(inventory, "2 × 25 kg")
        account = self.client.get(reverse("kayd_store:account_detail", args=[self.cash.pk]))
        self.assertContains(account, "$60.00")

        deleted = self.client.post(reverse("kayd_store:pos_delete", args=[sale.pk]))
        self.assertRedirects(deleted, reverse("kayd_store:pos"))
        self.assertFalse(Sale.objects.exists())
        self.sugar.refresh_from_db()
        self.cash.refresh_from_db()
        self.assertEqual(self.sugar.stock_on_hand, Decimal("50"))
        self.assertEqual(self.cash.total_received, Decimal("0.00"))

    def test_double_charge_token_only_creates_one_sale(self):
        page = self.client.get(reverse("kayd_store:pos"))
        token = pos_charge_token(page)
        payload = {
            "account": self.cash.pk,
            "sale_date": "2026-09-23",
            "notes": "",
            "amount_paid": "60",
            f"pay-{self.cash.pk}": "60",
            "charge_token": token,
            **sale_items_post(self.sugar, "25", "2", "1.20"),
        }
        first = self.client.post(reverse("kayd_store:pos"), payload)
        second = self.client.post(reverse("kayd_store:pos"), payload)
        self.assertEqual(Sale.objects.count(), 1)
        sale = Sale.objects.get()
        pos_print = f"{reverse('kayd_store:pos')}?print={sale.pk}"
        self.assertRedirects(first, pos_print)
        self.assertRedirects(second, pos_print)

    def test_registered_customer_can_take_goods_without_paying(self):
        buyer = Customer.objects.create(name="Cali", phone="245435435")
        page = self.client.get(reverse("kayd_store:pos"))
        self.assertContains(page, "On credit")
        self.assertContains(page, "Pay some")
        response = self.client.post(
            reverse("kayd_store:pos"),
            {
                "account": self.cash.pk,
                "customer": buyer.pk,
                "sale_date": "2026-10-26",
                "notes": "",
                "amount_paid": "0.00",
                f"pay-{self.cash.pk}": "0",
                "charge_token": pos_charge_token(page),
                **sale_items_post(self.sugar, "25", "1", "1.20"),
            },
        )
        sale = Sale.objects.get()
        self.assertRedirects(response, f"{reverse('kayd_store:pos')}?print={sale.pk}")
        self.assertEqual(sale.total, Decimal("30.00"))
        self.assertEqual(sale.amount_paid, Decimal("0.00"))
        self.assertEqual(sale.due, Decimal("30.00"))
        self.assertEqual(sale.customer, buyer)
        self.assertFalse(sale.payments.exists())
        self.cash.refresh_from_db()
        self.sugar.refresh_from_db()
        buyer.refresh_from_db()
        self.assertEqual(self.cash.balance, Decimal("0.00"))
        self.assertEqual(self.sugar.stock_on_hand, Decimal("25"))
        self.assertEqual(buyer.current_balance, Decimal("30.00"))
        invoice = self.client.get(reverse("kayd_store:pos_invoice", args=[sale.pk]))
        self.assertContains(invoice, "Payment")
        self.assertContains(invoice, "Credit")
        self.assertNotContains(invoice, "Cash $")

    def test_registered_customer_can_pay_part_and_the_rest_is_credit(self):
        buyer = Customer.objects.create(name="Amina", phone="061000000")
        page = self.client.get(reverse("kayd_store:pos"))
        response = self.client.post(
            reverse("kayd_store:pos"),
            {
                "account": self.cash.pk,
                "customer": buyer.pk,
                "sale_date": "2026-10-26",
                "notes": "",
                "amount_paid": "10.00",
                f"pay-{self.cash.pk}": "10.00",
                "charge_token": pos_charge_token(page),
                **sale_items_post(self.sugar, "25", "1", "1.20"),
            },
        )
        sale = Sale.objects.get()
        self.assertRedirects(response, f"{reverse('kayd_store:pos')}?print={sale.pk}")
        self.assertEqual(sale.total, Decimal("30.00"))
        self.assertEqual(sale.amount_paid, Decimal("10.00"))
        self.assertEqual(sale.due, Decimal("20.00"))
        self.assertEqual(sale.payments.get().amount, Decimal("10.00"))
        self.cash.refresh_from_db()
        buyer.refresh_from_db()
        self.assertEqual(self.cash.balance, Decimal("10.00"))
        self.assertEqual(buyer.current_balance, Decimal("20.00"))
        invoice = self.client.get(reverse("kayd_store:pos_invoice", args=[sale.pk]))
        self.assertContains(invoice, "Payment")
        self.assertContains(invoice, "Cash $10")
        self.assertContains(invoice, "Credit $20")

    def test_invoice_counts_a_payment_made_earlier_the_same_day(self):
        buyer = Customer.objects.create(name="Hodan")
        Sale.objects.create(
            account=self.cash,
            customer=buyer,
            sale_date=date(2026, 10, 26),
            total=Decimal("40.00"),
            amount_paid=Decimal("0.00"),
        )
        CustomerPayment.objects.create(
            customer=buyer,
            account=self.cash,
            payment_date=date(2026, 10, 26),
            amount=Decimal("15.00"),
        )
        later = Sale.objects.create(
            account=self.cash,
            customer=buyer,
            sale_date=date(2026, 10, 26),
            total=Decimal("10.00"),
            amount_paid=Decimal("0.00"),
        )
        page = self.client.get(reverse("kayd_store:pos_invoice", args=[later.pk]))
        self.assertContains(page, "Previous balance")
        self.assertContains(page, "$25.00")
        self.assertContains(page, "Account balance due")
        self.assertContains(page, "$35.00")

        CustomerPayment.objects.create(
            customer=buyer,
            account=self.cash,
            payment_date=date(2026, 10, 26),
            amount=Decimal("100.00"),
        )
        credit = Sale.objects.create(
            account=self.cash,
            customer=buyer,
            sale_date=date(2026, 10, 26),
            total=Decimal("10.00"),
            amount_paid=Decimal("0.00"),
        )
        credit_page = self.client.get(reverse("kayd_store:pos_invoice", args=[credit.pk]))
        self.assertContains(credit_page, "Previous credit")
        self.assertContains(credit_page, "$65.00")
        self.assertContains(credit_page, "Account credit")
        self.assertContains(credit_page, "$55.00")

    def test_delivery_name_is_optional_and_prints_on_the_invoice(self):
        buyer = Customer.objects.create(name="Hodan", phone="061111111")
        page = self.client.get(reverse("kayd_store:pos"))
        self.assertContains(page, "Delivered by")
        self.assertContains(page, "Who delivered? Optional")
        saved = self.client.post(
            reverse("kayd_store:pos"),
            {
                "account": self.cash.pk,
                "customer": buyer.pk,
                "sale_date": "2026-10-26",
                "notes": "",
                "delivered_by": "  Ali the driver  ",
                "amount_paid": "30.00",
                f"pay-{self.cash.pk}": "30.00",
                "charge_token": pos_charge_token(page),
                **sale_items_post(self.sugar, "25", "1", "1.20"),
            },
        )
        sale = Sale.objects.get()
        self.assertRedirects(saved, f"{reverse('kayd_store:pos')}?print={sale.pk}")
        self.assertEqual(sale.delivered_by, "Ali the driver")
        invoice = self.client.get(reverse("kayd_store:pos_invoice", args=[sale.pk]))
        self.assertContains(invoice, "Delivered by")
        self.assertContains(invoice, "Ali the driver")

        self.sugar.stock_on_hand = Decimal("50")
        self.sugar.save()
        again = self.client.get(reverse("kayd_store:pos"))
        plain = self.client.post(
            reverse("kayd_store:pos"),
            {
                "account": self.cash.pk,
                "customer": buyer.pk,
                "sale_date": "2026-10-26",
                "notes": "",
                "delivered_by": "",
                "amount_paid": "30.00",
                f"pay-{self.cash.pk}": "30.00",
                "charge_token": pos_charge_token(again),
                **sale_items_post(self.sugar, "25", "1", "1.20"),
            },
        )
        second = Sale.objects.exclude(pk=sale.pk).get()
        self.assertRedirects(plain, f"{reverse('kayd_store:pos')}?print={second.pk}")
        self.assertEqual(second.delivered_by, "")
        blank = self.client.get(reverse("kayd_store:pos_invoice", args=[second.pk]))
        self.assertNotContains(blank, "Delivered by")

    def test_delivery_works_for_walk_customers_and_walk_in(self):
        walker = Customer.objects.create(name="Amina", phone="061000000", is_walk=True)
        page = self.client.get(reverse("kayd_store:pos"))
        self.assertContains(page, 'id="pos-delivery-field"')
        self.assertNotContains(page, 'id="pos-delivery-field" hidden')
        saved = self.client.post(
            reverse("kayd_store:pos"),
            {
                "account": self.cash.pk,
                "customer": walker.pk,
                "sale_date": "2026-10-26",
                "notes": "",
                "delivered_by": "Hassan",
                "amount_paid": "30.00",
                f"pay-{self.cash.pk}": "30.00",
                "charge_token": pos_charge_token(page),
                **sale_items_post(self.sugar, "25", "1", "1.20"),
            },
        )
        sale = Sale.objects.get()
        self.assertRedirects(saved, f"{reverse('kayd_store:pos')}?print={sale.pk}")
        self.assertEqual(sale.customer, walker)
        self.assertTrue(sale.customer.is_walk)
        self.assertEqual(sale.delivered_by, "Hassan")

        self.sugar.stock_on_hand = Decimal("50")
        self.sugar.save()
        again = self.client.get(reverse("kayd_store:pos"))
        walk_in = self.client.post(
            reverse("kayd_store:pos"),
            {
                "account": self.cash.pk,
                "sale_date": "2026-10-26",
                "notes": "",
                "delivered_by": "Yusuf",
                "amount_paid": "30.00",
                f"pay-{self.cash.pk}": "30.00",
                "charge_token": pos_charge_token(again),
                **sale_items_post(self.sugar, "25", "1", "1.20"),
            },
        )
        plain = Sale.objects.exclude(pk=sale.pk).get()
        self.assertRedirects(walk_in, f"{reverse('kayd_store:pos')}?print={plain.pk}")
        self.assertIsNone(plain.customer)
        self.assertEqual(plain.delivered_by, "Yusuf")
        invoice = self.client.get(reverse("kayd_store:pos_invoice", args=[plain.pk]))
        self.assertContains(invoice, "Yusuf")

    def test_walk_in_cannot_take_goods_on_credit(self):
        page = self.client.get(reverse("kayd_store:pos"))
        response = self.client.post(
            reverse("kayd_store:pos"),
            {
                "account": self.cash.pk,
                "sale_date": "2026-10-26",
                "notes": "",
                "amount_paid": "0.00",
                "charge_token": pos_charge_token(page),
                **sale_items_post(self.sugar, "25", "1", "1.20"),
            },
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Choose a customer when the sale is not paid in full.")
        self.assertFalse(Sale.objects.exists())
        self.sugar.refresh_from_db()
        self.assertEqual(self.sugar.stock_on_hand, Decimal("50"))

    def test_sale_cannot_take_more_than_is_on_hand(self):
        page = self.client.get(reverse("kayd_store:pos"))
        response = self.client.post(
            reverse("kayd_store:pos"),
            {
                "account": self.cash.pk,
                "sale_date": "2026-09-23",
                "notes": "",
                "amount_paid": "120",
                f"pay-{self.cash.pk}": "120",
                "charge_token": pos_charge_token(page),
                **sale_items_post(self.sugar, "50", "2", "1.20"),
            },
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Not enough Sugar on hand (50 kg).")
        self.assertFalse(Sale.objects.exists())
        self.sugar.refresh_from_db()
        self.assertEqual(self.sugar.stock_on_hand, Decimal("50"))
        self.assertEqual(self.cash.total_received, Decimal("0.00"))

    def test_browser_float_price_is_rounded_and_the_sale_saves(self):
        page = self.client.get(reverse("kayd_store:pos"))
        response = self.client.post(
            reverse("kayd_store:pos"),
            {
                "account": self.cash.pk,
                "sale_date": "2026-10-16",
                "notes": "",
                "amount_paid": "20.00",
                f"pay-{self.cash.pk}": "20.00",
                "charge_token": pos_charge_token(page),
                **sale_items_post(self.sugar, "25", "1", "0.7999999999999999"),
            },
        )
        sale = Sale.objects.get()
        self.assertRedirects(response, f"{reverse('kayd_store:pos')}?print={sale.pk}")
        self.assertEqual(sale.items.get().unit_price, Decimal("0.800000"))
        self.assertEqual(sale.total, Decimal("20.00"))

    def test_unknown_sell_quantity_is_rejected(self):
        page = self.client.get(reverse("kayd_store:pos"))
        response = self.client.post(
            reverse("kayd_store:pos"),
            {
                "account": self.cash.pk,
                "sale_date": "2026-09-23",
                "notes": "",
                "amount_paid": "1.20",
                f"pay-{self.cash.pk}": "1.20",
                "charge_token": pos_charge_token(page),
                **sale_items_post(self.sugar, "10", "1", "1.20"),
            },
        )
        self.assertEqual(response.status_code, 200)
        self.assertFalse(Sale.objects.exists())
        self.sugar.refresh_from_db()
        self.assertEqual(self.sugar.stock_on_hand, Decimal("50"))

    def _charge_sugar(self, amount="60", unit_price="1.20", discount=""):
        page = self.client.get(reverse("kayd_store:pos"))
        payload = {
            "account": self.cash.pk,
            "sale_date": "2026-09-23",
            "notes": "",
            "amount_paid": amount,
            f"pay-{self.cash.pk}": amount,
            "charge_token": pos_charge_token(page),
            **sale_items_post(self.sugar, "25", "2", unit_price),
        }
        if discount != "":
            payload["discount"] = discount
        self.client.post(reverse("kayd_store:pos"), payload)
        return Sale.objects.get()

    def test_line_price_and_discount_change_the_cash_received(self):
        page = self.client.get(reverse("kayd_store:pos"))
        self.assertContains(page, "All sales")
        self.assertContains(page, "pos-discount")
        self.assertContains(page, "pos-price")
        sale = self._charge_sugar(amount="40", unit_price="1.00", discount="10")
        self.assertEqual(sale.discount, Decimal("10.00"))
        self.assertEqual(sale.total, Decimal("40.00"))
        self.cash.refresh_from_db()
        self.assertEqual(self.cash.balance, Decimal("40.00"))

    def test_return_puts_stock_and_money_back_on_the_same_account(self):
        sale = self._charge_sugar()
        item = sale.items.get()
        self.sugar.refresh_from_db()
        self.assertEqual(self.sugar.stock_on_hand, Decimal("0"))
        returned = self.client.post(
            reverse("kayd_store:pos_return", args=[sale.pk]),
            {f"return-{item.pk}": "1"},
        )
        self.assertRedirects(returned, reverse("kayd_store:pos_detail", args=[sale.pk]))
        sale.refresh_from_db()
        item.refresh_from_db()
        self.sugar.refresh_from_db()
        self.cash.refresh_from_db()
        self.assertEqual(item.count, Decimal("1"))
        self.assertEqual(sale.total, Decimal("30.00"))
        self.assertEqual(self.sugar.stock_on_hand, Decimal("25"))
        self.assertEqual(self.cash.balance, Decimal("30.00"))

    def test_edit_replaces_the_item_and_adjusts_the_account(self):
        rice = Product.objects.create(
            name="Rice",
            category=self.sugar.category,
            subcategory=self.sugar.subcategory,
            stock_unit="pcs",
            package_unit="Bag",
            package_content=Decimal("1"),
            cost_price=Decimal("3"),
            selling_price=Decimal("5"),
        )
        ProductSaleUnit.objects.create(
            product=rice, quantity=Decimal("1"), selling_price=Decimal("5")
        )
        rice.stock_on_hand = Decimal("10")
        rice.save()
        sale = self._charge_sugar()
        item = sale.items.get()
        edited = self.client.post(
            reverse("kayd_store:pos_edit", args=[sale.pk]),
            {
                f"product-{item.pk}": self.sugar.pk,
                f"quantity-{item.pk}": "25",
                f"count-{item.pk}": "2",
                f"price-{item.pk}": "30",
                f"remove-{item.pk}": "on",
                "new-0-choice": f"{rice.pk}:1",
                "new-0-count": "2",
                "new-0-price": "5",
                "discount": "0",
            },
        )
        self.assertRedirects(edited, reverse("kayd_store:pos_detail", args=[sale.pk]))
        sale.refresh_from_db()
        self.sugar.refresh_from_db()
        rice.refresh_from_db()
        self.cash.refresh_from_db()
        self.assertEqual(sale.total, Decimal("10.00"))
        self.assertEqual(sale.items.get().product, rice)
        self.assertEqual(self.sugar.stock_on_hand, Decimal("50"))
        self.assertEqual(rice.stock_on_hand, Decimal("8"))
        self.assertEqual(self.cash.balance, Decimal("10.00"))

    def test_edit_can_add_and_remove_items(self):
        rice = Product.objects.create(
            name="Rice",
            category=self.sugar.category,
            subcategory=self.sugar.subcategory,
            stock_unit="pcs",
            package_unit="Bag",
            package_content=Decimal("1"),
            cost_price=Decimal("3"),
            selling_price=Decimal("5"),
        )
        ProductSaleUnit.objects.create(
            product=rice, quantity=Decimal("1"), selling_price=Decimal("5")
        )
        rice.stock_on_hand = Decimal("10")
        rice.save()
        sale = self._charge_sugar()
        item = sale.items.get()
        page = self.client.get(reverse("kayd_store:pos_edit", args=[sale.pk]))
        self.assertContains(page, "Add an item")
        self.assertContains(page, "Remove")
        self.assertContains(page, "sale-edit-find")
        added = self.client.post(
            reverse("kayd_store:pos_edit", args=[sale.pk]),
            {
                f"product-{item.pk}": self.sugar.pk,
                f"quantity-{item.pk}": "25",
                f"count-{item.pk}": "2",
                f"price-{item.pk}": "30",
                "new-9-choice": f"{rice.pk}:1",
                "new-9-count": "1",
                "new-9-price": "5",
                "discount": "0",
            },
        )
        self.assertRedirects(added, reverse("kayd_store:pos_detail", args=[sale.pk]))
        sale.refresh_from_db()
        self.sugar.refresh_from_db()
        rice.refresh_from_db()
        self.cash.refresh_from_db()
        self.assertEqual(sale.items.count(), 2)
        self.assertEqual(sale.total, Decimal("65.00"))
        self.assertEqual(self.sugar.stock_on_hand, Decimal("0"))
        self.assertEqual(rice.stock_on_hand, Decimal("9"))
        self.assertEqual(self.cash.balance, Decimal("65.00"))
        sugar_line = sale.items.get(product=self.sugar)
        rice_line = sale.items.get(product=rice)
        removed = self.client.post(
            reverse("kayd_store:pos_edit", args=[sale.pk]),
            {
                f"product-{rice_line.pk}": rice.pk,
                f"quantity-{rice_line.pk}": "1",
                f"count-{rice_line.pk}": "1",
                f"price-{rice_line.pk}": "5",
                "discount": "0",
            },
        )
        self.assertRedirects(removed, reverse("kayd_store:pos_detail", args=[sale.pk]))
        sale.refresh_from_db()
        self.sugar.refresh_from_db()
        rice.refresh_from_db()
        self.cash.refresh_from_db()
        self.assertFalse(sale.items.filter(pk=sugar_line.pk).exists())
        self.assertEqual(sale.items.get().product, rice)
        self.assertEqual(sale.total, Decimal("5.00"))
        self.assertEqual(self.sugar.stock_on_hand, Decimal("50"))
        self.assertEqual(rice.stock_on_hand, Decimal("9"))
        self.assertEqual(self.cash.balance, Decimal("5.00"))

    def test_edit_can_set_who_delivered(self):
        sale = self._charge_sugar()
        item = sale.items.get()
        edited = self.client.post(
            reverse("kayd_store:pos_edit", args=[sale.pk]),
            {
                f"product-{item.pk}": self.sugar.pk,
                f"quantity-{item.pk}": "25",
                f"count-{item.pk}": "2",
                f"price-{item.pk}": "30",
                "delivered_by": "  Khadar  ",
                "discount": "0",
            },
        )
        self.assertRedirects(edited, reverse("kayd_store:pos_detail", args=[sale.pk]))
        sale.refresh_from_db()
        self.assertEqual(sale.delivered_by, "Khadar")
        detail = self.client.get(reverse("kayd_store:pos_detail", args=[sale.pk]))
        self.assertContains(detail, "Delivered by Khadar")

    def test_all_sales_can_be_searched_by_phone(self):
        buyer = Customer.objects.create(name="Amina", phone="0612345678", is_walk=True)
        page = self.client.get(reverse("kayd_store:pos"))
        self.client.post(
            reverse("kayd_store:pos"),
            {
                "account": self.cash.pk,
                "customer": buyer.pk,
                "sale_date": "2026-09-23",
                "notes": "",
                "amount_paid": "60",
                f"pay-{self.cash.pk}": "60",
                "charge_token": pos_charge_token(page),
                **sale_items_post(self.sugar, "25", "2", "1.20"),
            },
        )
        found = self.client.get(reverse("kayd_store:sale_list"), {"q": "0612345678"})
        self.assertContains(found, "Amina")
        self.assertContains(found, "Sept. 23, 2026")
        missing = self.client.get(reverse("kayd_store:sale_list"), {"q": "000"})
        self.assertContains(missing, "No sale matches")


class InventoryTests(TestCase):
    def setUp(self):
        login_as_owner(self.client)
        food = Category.objects.create(name="Food")
        grocery = Subcategory.objects.create(category=food, name="Grocery")
        self.sugar = Product.objects.create(
            name="Sugar",
            category=food,
            subcategory=grocery,
            stock_unit="kg",
            package_unit="Bag",
            package_content=Decimal("50"),
            cost_price=Decimal("0.80"),
            selling_price=Decimal("1.20"),
        )
        ProductSaleUnit.objects.create(product=self.sugar, quantity=Decimal("25"))

    def test_stock_can_be_set_for_the_pos(self):
        page = self.client.get(reverse("kayd_store:inventory_detail", args=[self.sugar.pk]))
        self.assertContains(page, "Set stock")
        self.assertContains(page, "0 kg")

        response = self.client.post(
            reverse("kayd_store:inventory_detail", args=[self.sugar.pk]),
            {"quantity": "75"},
        )
        self.assertRedirects(
            response, reverse("kayd_store:inventory_detail", args=[self.sugar.pk])
        )
        self.sugar.refresh_from_db()
        self.assertEqual(self.sugar.stock_on_hand, Decimal("75.000"))
        open_test_shift(self.client)
        pos = self.client.get(reverse("kayd_store:pos"))
        self.assertContains(pos, '"on_hand": "75"')
        self.assertContains(pos, "Sugar")

    def test_each_size_stock_is_adjusted_on_its_own(self):
        one_kg = ProductStockSize.objects.create(
            product=self.sugar, label="1kg", selling_price=Decimal("3.50")
        )
        half = ProductStockSize.objects.create(
            product=self.sugar, label="500g", selling_price=Decimal("2.00")
        )
        page = self.client.get(reverse("kayd_store:inventory_detail", args=[self.sugar.pk]))
        self.assertContains(page, "Adjust each size")
        self.assertContains(page, "Save 1kg")
        self.assertContains(page, "Save 500g")

        saved = self.client.post(
            reverse("kayd_store:inventory_detail", args=[self.sugar.pk]),
            {"size": one_kg.pk, f"s{one_kg.pk}-quantity": "10"},
        )
        self.assertRedirects(saved, reverse("kayd_store:inventory_detail", args=[self.sugar.pk]))
        one_kg.refresh_from_db()
        half.refresh_from_db()
        self.sugar.refresh_from_db()
        self.assertEqual(one_kg.stock_on_hand, Decimal("10.000"))
        self.assertEqual(half.stock_on_hand, Decimal("0.000"))
        self.assertEqual(self.sugar.stock_on_hand, Decimal("10.000"))

        self.client.post(
            reverse("kayd_store:inventory_detail", args=[self.sugar.pk]),
            {"size": half.pk, f"s{half.pk}-quantity": "4"},
        )
        one_kg.refresh_from_db()
        half.refresh_from_db()
        self.sugar.refresh_from_db()
        self.assertEqual(one_kg.stock_on_hand, Decimal("10.000"))
        self.assertEqual(half.stock_on_hand, Decimal("4.000"))
        self.assertEqual(self.sugar.stock_on_hand, Decimal("14.000"))


class ExpenseTests(TestCase):
    def setUp(self):
        login_as_owner(self.client)
        self.client.get(reverse("kayd_store:account_list"))
        self.cash = Account.objects.get(name="Cash")

    def test_expense_leaves_the_chosen_account(self):
        page = self.client.get(reverse("kayd_store:expense_list"))
        self.assertContains(page, "Expenses")
        self.assertContains(page, "Add expense")

        response = self.client.post(
            reverse("kayd_store:expense_create"),
            {
                "account": self.cash.pk,
                "expense_date": "2026-09-23",
                "description": "Rent",
                "amount": "40.00",
                "notes": "",
            },
        )
        expense = Expense.objects.get()
        self.assertRedirects(
            response, reverse("kayd_store:account_detail", args=[self.cash.pk])
        )
        self.assertEqual(expense.description, "Rent")
        self.assertEqual(expense.amount, Decimal("40.00"))
        self.cash.refresh_from_db()
        self.assertEqual(self.cash.total_expenses, Decimal("40.00"))
        self.assertEqual(self.cash.balance, Decimal("-40.00"))

        account = self.client.get(reverse("kayd_store:account_detail", args=[self.cash.pk]))
        self.assertContains(account, "Rent")
        self.assertContains(account, "$40.00")
        accounts = self.client.get(reverse("kayd_store:account_list"))
        self.assertContains(accounts, "Expenses")

        deleted = self.client.post(reverse("kayd_store:expense_delete", args=[expense.pk]))
        self.assertRedirects(
            deleted, reverse("kayd_store:account_detail", args=[self.cash.pk])
        )
        self.assertFalse(Expense.objects.exists())
        self.cash.refresh_from_db()
        self.assertEqual(self.cash.total_expenses, Decimal("0.00"))
        self.assertEqual(self.cash.balance, Decimal("0.00"))


class AuthTests(TestCase):
    def test_shop_requires_login_and_logout_returns_to_the_login_page(self):
        locked = self.client.get(reverse("kayd_store:dashboard"))
        self.assertRedirects(
            locked,
            f"{reverse('kayd_store:login')}?next={reverse('kayd_store:dashboard')}",
        )

        page = self.client.get(reverse("kayd_store:login"))
        self.assertContains(page, "Log in")
        self.assertNotContains(page, "Dashboard")

        rejected = self.client.post(
            reverse("kayd_store:login"),
            {"username": "owner", "password": "wrong-pass"},
        )
        self.assertEqual(rejected.status_code, 200)
        self.assertContains(rejected, "Please enter a correct username and password.")

        user = get_user_model().objects.create_user(username="owner", password="shop-pass")
        signed_in = self.client.post(
            reverse("kayd_store:login") + "?next=/pos/",
            {"username": "owner", "password": "shop-pass", "next": "/pos/"},
        )
        self.assertRedirects(signed_in, reverse("kayd_store:pos"))
        home = self.client.get(reverse("kayd_store:dashboard"))
        self.assertContains(home, "Log out")
        self.assertContains(home, user.username)

        signed_out = self.client.post(reverse("kayd_store:logout"))
        self.assertRedirects(signed_out, reverse("kayd_store:login"))
        locked_again = self.client.get(reverse("kayd_store:dashboard"))
        self.assertRedirects(
            locked_again,
            f"{reverse('kayd_store:login')}?next={reverse('kayd_store:dashboard')}",
        )

    def test_signup_creates_a_cashier_and_opens_the_shop(self):
        page = self.client.get(reverse("kayd_store:signup"))
        self.assertContains(page, "Sign up")
        self.assertContains(page, "Log in")

        mismatch = self.client.post(
            reverse("kayd_store:signup"),
            {
                "username": "amina",
                "password1": "shop-pass-19",
                "password2": "different-pass",
            },
        )
        self.assertEqual(mismatch.status_code, 200)
        self.assertContains(mismatch, "The two password fields didn’t match.")
        self.assertFalse(get_user_model().objects.filter(username="amina").exists())

        created = self.client.post(
            reverse("kayd_store:signup"),
            {
                "username": "amina",
                "password1": "shop-pass-19",
                "password2": "shop-pass-19",
            },
        )
        self.assertRedirects(created, reverse("kayd_store:dashboard"))
        user = get_user_model().objects.get(username="amina")
        self.assertFalse(user.is_staff)
        self.assertFalse(user.is_superuser)
        self.assertEqual(user.staff_profile.role, "cashier")
        self.assertTrue(user.staff_profile.can_pos)
        home = self.client.get(reverse("kayd_store:dashboard"))
        self.assertContains(home, "amina")
        self.assertContains(home, "Log out")


class StockDesignTests(TestCase):
    def setUp(self):
        login_as_owner(self.client)
        self.client.get(reverse("kayd_store:account_list"))
        grains = Category.objects.create(name="Grains")
        self.rice = Product.objects.create(
            name="Rice",
            category=grains,
            brand="Sunrise",
            stock_unit="kg",
            package_unit="Bag",
            package_content=Decimal("50"),
            buy_cost=Decimal("50"),
            low_stock_min=Decimal("25"),
        )
        ProductSaleUnit.objects.create(
            product=self.rice, quantity=Decimal("25"), selling_price=Decimal("18")
        )
        ProductSaleUnit.objects.create(
            product=self.rice, quantity=Decimal("12.5"), selling_price=Decimal("10")
        )
        self.supplier = Supplier.objects.create(name="Ahmed Wholesalers", phone="610000000")
        self.cash = Account.objects.get(name="Cash")

    def test_each_purchase_is_its_own_batch_and_updates_the_supplier(self):
        self.assertEqual(self.rice.sale_units.get(quantity=Decimal("25")).selling_price, Decimal("18"))
        self.assertNotEqual(
            self.rice.sale_units.get(quantity=Decimal("25")).selling_price,
            self.rice.sale_units.get(quantity=Decimal("12.5")).selling_price * 2,
        )
        created = self.client.post(
            reverse("kayd_store:stock_batch_create"),
            {
                "product": self.rice.pk,
                "supplier": self.supplier.pk,
                "quantity": "20",
                "cost": "50",
                "purchased_on": "2026-09-26",
                "alert_days": "30",
                "amount_paid": "600",
                "pay_account": self.cash.pk,
            },
        )
        self.assertRedirects(created, reverse("kayd_store:purchase_list"))
        self.rice.refresh_from_db()
        self.assertEqual(self.rice.stock_on_hand, Decimal("1000.000"))
        batch = StockBatch.objects.get()
        self.assertEqual(batch.line_total, Decimal("1000.00"))
        self.assertEqual(batch.quantity_left, Decimal("1000.000"))
        self.assertEqual(self.supplier.current_balance, Decimal("400.00"))
        self.assertTrue(
            SupplierProduct.objects.filter(supplier=self.supplier, product=self.rice).exists()
        )
        again = self.client.post(
            reverse("kayd_store:stock_batch_create"),
            {
                "product": self.rice.pk,
                "supplier": self.supplier.pk,
                "quantity": "1",
                "cost": "55",
                "purchased_on": "2026-09-27",
                "expiry_date": "2026-10-01",
                "alert_days": "30",
                "amount_paid": "0",
            },
        )
        self.assertRedirects(again, reverse("kayd_store:purchase_list"))
        self.assertEqual(StockBatch.objects.count(), 2)
        self.rice.refresh_from_db()
        self.assertEqual(self.rice.stock_on_hand, Decimal("1050.000"))
        page = self.client.get(reverse("kayd_store:alerts"))
        self.assertContains(page, "Rice")
        self.assertContains(page, "Oct. 1, 2026")
        self.assertContains(page, "21.000 Bag")


class StatementTests(TestCase):
    def setUp(self):
        login_as_owner(self.client)
        food = Category.objects.create(name="Food")
        grocery = Subcategory.objects.create(category=food, name="Grocery")
        self.sugar = Product.objects.create(
            name="Sugar",
            category=food,
            subcategory=grocery,
            stock_unit="kg",
            package_unit="Bag",
            package_content=Decimal("50"),
            cost_price=Decimal("0.80"),
            selling_price=Decimal("1.20"),
        )
        ProductSaleUnit.objects.create(product=self.sugar, quantity=Decimal("25"))
        self.sugar.stock_on_hand = Decimal("50")
        self.sugar.save()
        self.client.get(reverse("kayd_store:account_list"))
        self.cash = Account.objects.get(name="Cash")
        self.customer = Customer.objects.create(name="Amina", phone="0612345678")
        sale = Sale.objects.create(
            account=self.cash,
            customer=self.customer,
            sale_date=date(2026, 9, 23),
            total=Decimal("60.00"),
            amount_paid=Decimal("20.00"),
        )
        SaleItem.objects.create(
            sale=sale,
            product=self.sugar,
            quantity=Decimal("25"),
            count=Decimal("2"),
            unit_price=Decimal("1.20"),
            stock_unit="kg",
        )
        Expense.objects.create(
            account=self.cash,
            expense_date=date(2026, 9, 23),
            description="Rent",
            amount=Decimal("5.00"),
        )

    def test_income_statement_uses_cost_of_goods_sold(self):
        page = self.client.get(
            reverse("kayd_store:report_income"),
            {"period": "custom", "start": "2026-09-01", "end": "2026-09-30"},
        )
        self.assertContains(page, "Sales revenue")
        self.assertContains(page, "$60.00")
        self.assertContains(page, "Cost of goods sold")
        self.assertContains(page, "$40.00")
        self.assertContains(page, "Gross profit")
        self.assertContains(page, "$20.00")
        self.assertContains(page, "Net income")
        self.assertContains(page, "$15.00")

    def test_reports_page_has_the_statement_buttons(self):
        page = self.client.get(reverse("kayd_store:reports"))
        self.assertContains(page, "Income statement")
        self.assertContains(page, "Lacagta aan customers-ka ku leenahay")
        self.assertContains(page, "Lacagta ay inagu leeyihiin suppliers-ku")

    def test_deposit_and_bill_reports_list_the_period(self):
        from .models import CustomerDailyEntry, CustomerDailyPlan

        CustomerDailyEntry.objects.create(
            customer=self.customer,
            account=self.cash,
            kind=CustomerDailyEntry.DEPOSIT,
            entry_date=date(2026, 9, 23),
            amount=Decimal("100.00"),
            exchange_rate=Decimal("11500"),
        )
        CustomerDailyPlan.objects.create(
            customer=self.customer,
            daily_amount=Decimal("3.00"),
            daily_shillings=Decimal("30000"),
        )
        CustomerDailyEntry.objects.create(
            customer=self.customer,
            account=self.cash,
            kind=CustomerDailyEntry.TAKE,
            entry_date=date(2026, 9, 23),
            amount=Decimal("3.00"),
            shillings=Decimal("30000"),
            notes="Today",
        )
        supplier = Supplier.objects.create(name="Sunrise")
        Purchase.objects.create(
            supplier=supplier,
            purchase_date=date(2026, 9, 23),
            total=Decimal("30.00"),
        )
        query = {"period": "custom", "start": "2026-09-01", "end": "2026-09-30"}
        home = self.client.get(reverse("kayd_store:reports"), query)
        self.assertContains(home, "Sales")
        self.assertContains(home, "Net cash")
        self.assertContains(home, "Deposit cash")
        self.assertContains(home, ">Daily cash bill<")
        self.assertNotContains(home, ">Bill out<")
        self.assertNotContains(home, ">Bill in<")
        self.assertContains(home, "1 daily bill this period")

        other_day = self.client.get(
            reverse("kayd_store:report_section", args=["daily_cash"]),
            {"period": "custom", "start": "2026-12-06", "end": "2026-12-06"},
        )
        self.assertNotContains(other_day, "Amina")

        daily = self.client.get(reverse("kayd_store:report_section", args=["daily_cash"]), query)
        self.assertContains(daily, "Amina")
        self.assertContains(daily, "$3.00")
        self.assertContains(daily, "Each day 30,000 SLSh")
        self.assertContains(daily, "1 Sep 2026")

        deposits = self.client.get(reverse("kayd_store:report_section", args=["deposits"]))
        self.assertContains(deposits, "Deposit cash")
        self.assertContains(deposits, "Amina")
        self.assertContains(deposits, "$100.00")
        self.assertContains(deposits, "1,120,000 SLSh left")
        self.assertContains(deposits, "Cash")
        self.assertContains(deposits, "$97.39 left")
        self.assertContains(deposits, "taken $3.00")
        self.assertContains(deposits, "bought $60.00")
        self.assertContains(deposits, "Sugar")

    def test_reminder_day_opens_a_statement_you_can_print(self):
        saved = self.client.post(
            reverse("kayd_store:customer_remind", args=[self.customer.pk]),
            {"remind_on": date.today().isoformat()},
        )
        self.assertRedirects(saved, reverse("kayd_store:customer_detail", args=[self.customer.pk]))
        alerts = self.client.get(reverse("kayd_store:alerts"))
        self.assertContains(alerts, "Amina")
        self.assertContains(alerts, "Print or save")
        self.assertContains(alerts, "$40.00")
        statement = self.client.get(reverse("kayd_store:customer_statement", args=[self.customer.pk]))
        days = (date.today() - date(2026, 9, 23)).days
        self.assertContains(statement, "Amount owed")
        self.assertContains(statement, "$40.00")
        self.assertContains(statement, f"{days} day")
        self.assertContains(statement, "Last payment")
        self.assertContains(statement, "23 Sep 2026")
        self.assertContains(statement, "$20.00")
        self.assertContains(statement, "Print or save")
        later = self.client.post(
            reverse("kayd_store:customer_remind", args=[self.customer.pk]),
            {"remind_on": (date.today() + timedelta(days=3)).isoformat()},
        )
        self.assertRedirects(later, reverse("kayd_store:customer_detail", args=[self.customer.pk]))
        quiet = self.client.get(reverse("kayd_store:alerts"))
        self.assertNotContains(quiet, "Print or save")


class ShiftTests(TestCase):
    def setUp(self):
        login_as_owner(self.client)
        food = Category.objects.create(name="Food")
        self.sugar = Product.objects.create(
            name="Sugar",
            category=food,
            stock_unit="kg",
            package_unit="Bag",
            package_content=Decimal("50"),
            selling_price=Decimal("1.20"),
        )
        ProductSaleUnit.objects.create(product=self.sugar, quantity=Decimal("25"))
        self.sugar.stock_on_hand = Decimal("50")
        self.sugar.save()
        self.client.get(reverse("kayd_store:account_list"))
        self.cash = Account.objects.get(name="Cash")

    def _charge(self, amount="30.00"):
        page = self.client.get(reverse("kayd_store:pos"))
        return self.client.post(
            reverse("kayd_store:pos"),
            {
                "account": self.cash.pk,
                "sale_date": "2026-10-16",
                "notes": "",
                "amount_paid": amount,
                f"pay-{self.cash.pk}": amount,
                "charge_token": pos_charge_token(page),
                **sale_items_post(self.sugar, "25", "1", "1.20"),
            },
        )

    def test_an_open_shift_keeps_the_sale_and_the_drawer(self):
        opened = self.client.post(
            reverse("kayd_store:shift_open"),
            {"opening_cash": "10.00"},
        )
        self.assertRedirects(opened, reverse("kayd_store:pos"))
        again = self.client.post(
            reverse("kayd_store:shift_open"),
            {"opening_cash": "5.00"},
        )
        self.assertRedirects(again, reverse("kayd_store:pos"))
        self.assertEqual(Shift.objects.filter(status=Shift.OPEN).count(), 1)
        pos = self.client.get(reverse("kayd_store:pos"))
        self.assertContains(pos, "Shift open")
        self.assertNotContains(pos, "Open shift / Fur shaqada")

        sold = self._charge()
        self.assertEqual(sold.status_code, 302)
        shift = Shift.objects.get(status=Shift.OPEN)
        sale = Sale.objects.get()
        self.assertEqual(sale.shift, shift)
        home = self.client.get(reverse("kayd_store:shift_home"))
        self.assertContains(home, "Expected in drawer")
        self.assertContains(home, "$40.00")

        closed = self.client.post(
            reverse("kayd_store:shift_close"),
            {"closing_cash": "38.00"},
        )
        self.assertRedirects(closed, reverse("kayd_store:shift_home"))
        shift.refresh_from_db()
        self.assertEqual(shift.status, Shift.CLOSED)
        self.assertEqual(shift.closing_cash, Decimal("38.00"))
        self.assertEqual(shift.drawer()["difference"], Decimal("-2.00"))
        done = self.client.get(reverse("kayd_store:shift_home"))
        self.assertContains(done, "Open shift")
        self.assertContains(done, "$-2.00")

        self.sugar.stock_on_hand = Decimal("50")
        self.sugar.save()
        blocked = self.client.post(
            reverse("kayd_store:pos"),
            {
                "account": self.cash.pk,
                "sale_date": "2026-10-16",
                "amount_paid": "30.00",
                f"pay-{self.cash.pk}": "30.00",
                **sale_items_post(self.sugar, "25", "1", "1.20"),
            },
        )
        self.assertRedirects(blocked, reverse("kayd_store:pos"))
        self.assertEqual(Sale.objects.count(), 1)
        gate = self.client.get(reverse("kayd_store:pos"))
        self.assertContains(gate, "Marka hore fur shift")
        self.assertNotContains(gate, 'id="pos-charge"')


class CartonVariantTests(TestCase):
    def setUp(self):
        login_as_owner(self.client)
        self.category = Category.objects.create(name="Cooking Oil")
        self.supplier = Supplier.objects.create(name="ABC Supplier")
        self.client.get(reverse("kayd_store:account_list"))
        self.cash = Account.objects.get(name="Cash")
        open_test_shift(self.client)

    def test_a_carton_purchase_becomes_bottles_and_sales_take_bottles(self):
        form = self.client.get(reverse("kayd_store:product_create"))
        self.assertContains(form, "Geli tirada ku jira hal kartoon")
        self.assertContains(form, "Geli qiimaha hal kartoon ku soo iibsaday")
        self.assertContains(form, "Add carton")
        created = self.client.post(
            reverse("kayd_store:product_create"),
            {
                "name": "Cooking Oil",
                "category": self.category.pk,
                "brand": "Sundrop",
                "stock_unit": "pcs",
                "package_unit": "Carton",
                "package_content": "1",
                **sale_units_post(["1"]),
                "stock_sizes-TOTAL_FORMS": "1",
                "stock_sizes-INITIAL_FORMS": "0",
                "stock_sizes-MIN_NUM_FORMS": "0",
                "stock_sizes-MAX_NUM_FORMS": "1000",
                "stock_sizes-0-id": "",
                "stock_sizes-0-label": "1 L",
                "stock_sizes-0-pieces_per_carton": "10",
                "stock_sizes-0-selling_price": "2",
                "stock_sizes-0-carton_price": "19",
            },
        )
        self.assertRedirects(created, reverse("kayd_store:product_list"))
        product = Product.objects.get(name="Cooking Oil", brand="Sundrop")
        size = product.stock_sizes.get()
        self.assertEqual(size.pieces_per_carton, 10)
        self.assertEqual(size.selling_price, Decimal("2.00"))
        self.assertEqual(size.carton_price, Decimal("19.00"))

        self.client.post(
            reverse("kayd_store:purchase_create"),
            {
                "supplier": self.supplier.pk,
                "purchase_date": "2026-10-22",
                "notes": "",
                **purchase_items_post(product, "5", "Carton"),
            },
        )
        purchase = Purchase.objects.get()
        item = purchase.items.get()
        received = self.client.post(
            reverse("kayd_store:purchase_receive", args=[purchase.pk]),
            {
                f"receive-{item.pk}": "5",
                f"cost-{item.pk}": "15",
                f"sell-{item.pk}": "2",
                f"stock-size-{item.pk}": size.pk,
                f"expiry-{item.pk}": "2027-12-31",
            },
        )
        self.assertRedirects(received, reverse("kayd_store:inventory_list"))
        product.refresh_from_db()
        size.refresh_from_db()
        self.assertEqual(product.stock_on_hand, Decimal("50"))
        self.assertEqual(size.stock_on_hand, Decimal("50"))
        self.assertEqual(size.full_cartons, 5)
        self.assertEqual(size.loose_bottles, Decimal("0"))
        self.assertEqual(product.cost_price, Decimal("1.50"))

        detail = self.client.get(reverse("kayd_store:inventory_detail", args=[product.pk]))
        self.assertContains(detail, "5 cartons")
        self.assertContains(detail, "0 loose")

        page = self.client.get(reverse("kayd_store:pos"))
        self.assertContains(page, "1 L")
        self.assertContains(page, '"per": 10')
        sold = self.client.post(
            reverse("kayd_store:pos"),
            {
                "account": self.cash.pk,
                "sale_date": "2026-10-22",
                "notes": "",
                "amount_paid": "6.00",
                f"pay-{self.cash.pk}": "6.00",
                "charge_token": pos_charge_token(page),
                **sale_items_post(product, "1", "3", "2.00", stock_size=size.pk),
            },
        )
        sale = Sale.objects.get()
        self.assertRedirects(sold, f"{reverse('kayd_store:pos')}?print={sale.pk}")
        size.refresh_from_db()
        self.assertEqual(size.stock_on_hand, Decimal("47"))
        self.assertEqual(size.full_cartons, 4)
        self.assertEqual(size.loose_bottles, Decimal("7"))
        self.assertEqual(sale.total, Decimal("6.00"))

        page = self.client.get(reverse("kayd_store:pos"))
        carton = self.client.post(
            reverse("kayd_store:pos"),
            {
                "account": self.cash.pk,
                "sale_date": "2026-10-22",
                "notes": "",
                "amount_paid": "19.00",
                f"pay-{self.cash.pk}": "19.00",
                "charge_token": pos_charge_token(page),
                **sale_items_post(product, "10", "1", "1.900000", stock_size=size.pk),
            },
        )
        carton_sale = Sale.objects.order_by("-pk").first()
        self.assertRedirects(carton, f"{reverse('kayd_store:pos')}?print={carton_sale.pk}")
        size.refresh_from_db()
        self.assertEqual(size.stock_on_hand, Decimal("37"))
        self.assertEqual(carton_sale.total, Decimal("19.00"))
        self.assertEqual(carton_sale.items.get().stock_taken, Decimal("10.000"))

    def test_one_size_keeps_a_carton_of_5_and_a_carton_of_10(self):
        created = self.client.post(
            reverse("kayd_store:product_create"),
            {
                "name": "Cooking Oil",
                "category": self.category.pk,
                "brand": "Sundrop",
                "stock_unit": "pcs",
                "package_unit": "Carton",
                "package_content": "1",
                **sale_units_post(["1"]),
                "stock_sizes-TOTAL_FORMS": "1",
                "stock_sizes-INITIAL_FORMS": "0",
                "stock_sizes-MIN_NUM_FORMS": "0",
                "stock_sizes-MAX_NUM_FORMS": "1000",
                "stock_sizes-0-id": "",
                "stock_sizes-0-label": "1 L",
                "stock_sizes-0-selling_price": "2",
                "stock_sizes-0-carton-0-pieces": "5",
                "stock_sizes-0-carton-0-buy": "7.50",
                "stock_sizes-0-carton-0-price": "9",
                "stock_sizes-0-carton-1-pieces": "10",
                "stock_sizes-0-carton-1-price": "17",
            },
        )
        self.assertRedirects(created, reverse("kayd_store:product_list"))
        product = Product.objects.get(brand="Sundrop")
        size = product.stock_sizes.get()
        self.assertEqual(
            list(size.cartons.values_list("pieces", "price", "buy_cost")),
            [(5, Decimal("9.00"), Decimal("7.50")), (10, Decimal("17.00"), Decimal("0.00"))],
        )

        def receive(carton, cost):
            self.client.post(
                reverse("kayd_store:purchase_create"),
                {
                    "supplier": self.supplier.pk,
                    "purchase_date": "2026-10-22",
                    "notes": "",
                    **purchase_items_post(product, "1", "Carton"),
                },
            )
            purchase = Purchase.objects.order_by("-pk").first()
            item = purchase.items.get()
            self.client.post(
                reverse("kayd_store:purchase_receive", args=[purchase.pk]),
                {
                    f"receive-{item.pk}": "1",
                    f"cost-{item.pk}": cost,
                    f"sell-{item.pk}": "2",
                    f"stock-size-{item.pk}": size.pk,
                    f"receive-carton-{item.pk}": carton.pk,
                },
            )

        five = size.cartons.get(pieces=5)
        ten = size.cartons.get(pieces=10)
        receive(five, "8")
        receive(ten, "15")
        size.refresh_from_db()
        self.assertEqual(size.stock_on_hand, Decimal("15"))
        detail = self.client.get(reverse("kayd_store:inventory_detail", args=[product.pk]))
        self.assertContains(detail, "carton 5")
        self.assertContains(detail, "carton 10")
        self.assertContains(detail, "15 pcs")


class DailyPillTests(TestCase):
    def setUp(self):
        login_as_owner(self.client)
        self.client.get(reverse("kayd_store:account_list"))
        self.cash = Account.objects.get(name="Cash")
        self.buyer = Customer.objects.create(name="Cali", phone="061222333")

    def _post(self, **data):
        return self.client.post(
            reverse("kayd_store:customer_daily", args=[self.buyer.pk]),
            data,
        )

    def test_deposit_daily_take_advance_and_a_missed_day(self):
        page = self.client.get(reverse("kayd_store:customer_detail", args=[self.buyer.pk]))
        self.assertContains(page, "Daily pills")
        self.assertContains(page, "Give today")
        self.assertContains(page, "Didn't come")

        saved = self._post(action="rate", daily_shillings="3")
        self.assertRedirects(saved, reverse("kayd_store:customer_detail", args=[self.buyer.pk]))
        deposited = self._post(
            action="deposit",
            amount="100.00",
            exchange_rate="1",
            account=self.cash.pk,
            entry_date="2026-10-31",
        )
        self.assertRedirects(deposited, reverse("kayd_store:customer_detail", args=[self.buyer.pk]))
        took = self._post(
            action="take",
            account=self.cash.pk,
            entry_date="2026-10-31",
        )
        self.assertRedirects(took, reverse("kayd_store:customer_detail", args=[self.buyer.pk]))
        again = self.client.post(
            reverse("kayd_store:customer_daily", args=[self.buyer.pk]),
            {
                "action": "take",
                "account": self.cash.pk,
                "entry_date": "2026-10-31",
            },
            follow=True,
        )
        self.assertContains(again, "That day already has a take")
        advance = self._post(
            action="advance",
            days="2",
            account=self.cash.pk,
            entry_date="2026-10-31",
        )
        self.assertRedirects(advance, reverse("kayd_store:customer_detail", args=[self.buyer.pk]))
        missed = self._post(action="missed", entry_date="2026-11-01")
        self.assertRedirects(missed, reverse("kayd_store:customer_detail", args=[self.buyer.pk]))

        self.buyer.refresh_from_db()
        self.cash.refresh_from_db()
        self.assertEqual(self.buyer.pill_balance(), Decimal("91.00"))
        self.assertEqual(self.buyer.current_balance, Decimal("0.00"))
        self.assertEqual(self.cash.balance, Decimal("91.00"))
        page = self.client.get(reverse("kayd_store:customer_detail", args=[self.buyer.pk]))
        self.assertContains(page, "Dollars left")
        self.assertContains(page, "$91.00")
        self.assertContains(page, "30")
        self.assertContains(page, "Cash $100.00")
        self.assertContains(page, "3 SLSh")
        self.assertContains(page, "Didn't come")

    def test_a_missed_day_does_not_take_money_and_a_take_cannot_pass_the_pot(self):
        self._post(action="rate", daily_shillings="3")
        self._post(
            action="deposit",
            amount="3.00",
            exchange_rate="1",
            account=self.cash.pk,
            entry_date="2026-10-31",
        )
        missed = self._post(action="missed", entry_date="2026-10-31")
        self.assertRedirects(missed, reverse("kayd_store:customer_detail", args=[self.buyer.pk]))
        self.buyer.refresh_from_db()
        self.assertEqual(self.buyer.pill_balance(), Decimal("3.00"))
        took = self._post(action="take", account=self.cash.pk, entry_date="2026-10-31")
        self.assertRedirects(took, reverse("kayd_store:customer_detail", args=[self.buyer.pk]))
        self.buyer.refresh_from_db()
        self.assertEqual(self.buyer.pill_balance(), Decimal("0.00"))
        self.assertFalse(
            self.buyer.daily_entries.filter(kind="missed", entry_date=date(2026, 10, 31)).exists()
        )
        empty = self.client.post(
            reverse("kayd_store:customer_daily", args=[self.buyer.pk]),
            {"action": "take", "account": self.cash.pk, "entry_date": "2026-11-01"},
            follow=True,
        )
        self.assertContains(empty, "Only $0.00 is left in the pill fund.")

    def test_cash_drawer_counts_a_pill_deposit_and_a_take(self):
        open_test_shift(self.client, "10.00")
        self._post(action="rate", daily_shillings="3")
        self._post(
            action="deposit",
            amount="100.00",
            exchange_rate="1",
            account=self.cash.pk,
            entry_date="2026-10-31",
        )
        self._post(action="take", account=self.cash.pk, entry_date="2026-10-31")
        shift = Shift.objects.get(status=Shift.OPEN)
        drawer = shift.drawer()
        self.assertEqual(drawer["pill_cash_in"], Decimal("100.00"))
        self.assertEqual(drawer["pill_cash_out"], Decimal("3.00"))
        self.assertEqual(drawer["expected"], Decimal("107.00"))

    def test_manual_take_uses_the_amount_typed(self):
        self._post(action="rate", daily_shillings="4")
        self._post(
            action="deposit",
            amount="10.00",
            exchange_rate="1",
            account=self.cash.pk,
            entry_date="2026-10-31",
        )
        taken = self.client.post(
            reverse("kayd_store:customer_daily", args=[self.buyer.pk]),
            {
                "action": "take",
                "account": self.cash.pk,
                "entry_date": "2026-10-31",
            },
            follow=True,
        )
        self.assertContains(taken, "4 SLSh")
        self.assertContains(taken, "Deducted $4.00")
        self.buyer.refresh_from_db()
        self.assertEqual(self.buyer.pill_balance(), Decimal("6.00"))

    def test_auto_take_runs_each_open_day_and_skips_a_missed_day(self):
        today = timezone.localdate()
        yesterday = today - timedelta(days=1)
        self._post(
            action="deposit",
            amount="12.00",
            exchange_rate="1",
            account=self.cash.pk,
            entry_date=yesterday.isoformat(),
        )
        CustomerDailyPlan.objects.create(
            customer=self.buyer,
            daily_amount=Decimal("3.00"),
            daily_shillings=Decimal("3.00"),
            take_mode=CustomerDailyPlan.AUTO,
            auto_since=yesterday,
        )
        page = self.client.get(reverse("kayd_store:customer_detail", args=[self.buyer.pk]))
        self.assertContains(page, "SLSh")
        self.buyer.refresh_from_db()
        self.assertEqual(self.buyer.pill_taken(), Decimal("6.00"))
        self.assertEqual(self.buyer.daily_entries.filter(kind="take").count(), 2)
        again = self.client.get(reverse("kayd_store:customer_detail", args=[self.buyer.pk]))
        self.assertContains(again, "SLSh")
        self.buyer.refresh_from_db()
        self.assertEqual(self.buyer.daily_entries.filter(kind="take").count(), 2)

        other = Customer.objects.create(name="Hodan")
        self.client.post(
            reverse("kayd_store:customer_daily", args=[other.pk]),
            {
                "action": "deposit",
                "amount": "9.00",
                "exchange_rate": "1",
                "account": self.cash.pk,
                "entry_date": yesterday.isoformat(),
            },
        )
        self.client.post(
            reverse("kayd_store:customer_daily", args=[other.pk]),
            {"action": "missed", "entry_date": yesterday.isoformat()},
        )
        CustomerDailyPlan.objects.create(
            customer=other,
            daily_amount=Decimal("3.00"),
            daily_shillings=Decimal("3.00"),
            take_mode=CustomerDailyPlan.AUTO,
            auto_since=yesterday,
        )
        self.client.get(reverse("kayd_store:customer_detail", args=[other.pk]))
        other.refresh_from_db()
        self.assertEqual(other.pill_taken(), Decimal("3.00"))
        self.assertFalse(other.daily_entries.filter(kind="take", entry_date=yesterday).exists())

    def test_a_dollar_deposit_locks_the_shilling_rate(self):
        missing = self.client.post(
            reverse("kayd_store:customer_daily", args=[self.buyer.pk]),
            {
                "action": "deposit",
                "amount": "10.00",
                "account": self.cash.pk,
                "entry_date": "2026-10-31",
            },
            follow=True,
        )
        self.assertContains(missing, "Enter how many shillings for $1.")
        self.assertEqual(self.buyer.daily_entries.count(), 0)
        self._post(
            action="deposit",
            amount="100.00",
            exchange_rate="11500",
            account=self.cash.pk,
            entry_date="2026-10-31",
        )
        self._post(action="rate", daily_shillings="30000")
        taken = self.client.post(
            reverse("kayd_store:customer_daily", args=[self.buyer.pk]),
            {
                "action": "take",
                "account": self.cash.pk,
                "entry_date": "2026-11-01",
            },
            follow=True,
        )
        self.assertContains(taken, "30,000 SLSh")
        self.assertContains(taken, "Deducted $2.61")
        take = self.buyer.daily_entries.get(kind="take")
        self.assertEqual(take.shillings, Decimal("30000.00"))
        self.assertEqual(take.amount, Decimal("2.61"))
        self.cash.refresh_from_db()
        self.buyer.refresh_from_db()
        self.assertEqual(self.cash.balance, Decimal("97.39"))
        self.assertEqual(self.buyer.pill_balance(), Decimal("97.39"))
        self.assertEqual(self.buyer.current_balance, Decimal("0.00"))
        account_page = self.client.get(reverse("kayd_store:account_detail", args=[self.cash.pk]))
        self.assertContains(account_page, "$97.39")
        self.assertNotContains(account_page, "SLSh")
        self.assertNotContains(account_page, "30,000")

    def test_an_older_rate_does_not_change_a_later_deposit(self):
        self._post(
            action="deposit",
            amount="10.00",
            exchange_rate="1000",
            account=self.cash.pk,
            entry_date="2026-10-31",
        )
        self._post(
            action="deposit",
            amount="10.00",
            exchange_rate="2000",
            account=self.cash.pk,
            entry_date="2026-11-01",
        )
        old = self.buyer.daily_entries.get(kind="deposit", exchange_rate=Decimal("1000"))
        new = self.buyer.daily_entries.get(kind="deposit", exchange_rate=Decimal("2000"))
        self.assertEqual(new.shillings, Decimal("20000.00"))

        page = self.client.get(reverse("kayd_store:customer_detail", args=[self.buyer.pk]))
        self.assertContains(page, "$1 = 1,000")
        self.assertContains(page, "$1 = 2,000")
        self.assertContains(page, "Pay from")
        self.assertContains(page, f'value="{new.pk}" selected')

        self._post(action="rate", daily_shillings="4000")
        from_new = self.client.post(
            reverse("kayd_store:customer_daily", args=[self.buyer.pk]),
            {
                "action": "take",
                "account": self.cash.pk,
                "entry_date": "2026-11-02",
            },
            follow=True,
        )
        self.assertContains(from_new, "Deducted $2.00")
        self.assertContains(from_new, "at $1 = 2,000")
        paid_new = new.payouts.get()
        self.assertEqual(paid_new.amount, Decimal("2.00"))
        self.assertEqual(paid_new.shillings, Decimal("4000.00"))
        self.assertEqual(old.payouts.count(), 0)

        self._post(action="rate", daily_shillings="5000")
        from_old = self.client.post(
            reverse("kayd_store:customer_daily", args=[self.buyer.pk]),
            {
                "action": "take",
                "deposit_pot": str(old.pk),
                "account": self.cash.pk,
                "entry_date": "2026-11-03",
            },
            follow=True,
        )
        self.assertContains(from_old, "Deducted $5.00")
        self.assertContains(from_old, "at $1 = 1,000")
        self.assertEqual(old.payouts.get().amount, Decimal("5.00"))

        self._post(action="rate", daily_shillings="17000")
        too_big = self.client.post(
            reverse("kayd_store:customer_daily", args=[self.buyer.pk]),
            {
                "action": "take",
                "account": self.cash.pk,
                "entry_date": "2026-11-04",
            },
            follow=True,
        )
        self.assertContains(too_big, "keeps its own rate")
        self.assertEqual(old.payouts.count(), 1)
        self.assertEqual(new.payouts.count(), 1)
        self.buyer.refresh_from_db()
        self.cash.refresh_from_db()
        self.assertEqual(self.buyer.pill_balance(), Decimal("13.00"))
        self.assertEqual(self.cash.balance, Decimal("13.00"))
        self.assertEqual(self.buyer.current_balance, Decimal("0.00"))

    def test_can_give_today_an_advance_a_delay_or_any_amount(self):
        self._post(action="rate", daily_shillings="3")
        self._post(
            action="deposit",
            amount="20.00",
            exchange_rate="1",
            account=self.cash.pk,
            entry_date="2026-11-01",
        )
        self._post(action="take", account=self.cash.pk, entry_date="2026-11-01")
        self._post(
            action="advance",
            days="2",
            account=self.cash.pk,
            entry_date="2026-11-02",
        )
        covered = self.client.post(
            reverse("kayd_store:customer_daily", args=[self.buyer.pk]),
            {"action": "take", "account": self.cash.pk, "entry_date": "2026-11-03"},
            follow=True,
        )
        self.assertContains(covered, "That day already has a take")
        self._post(action="missed", entry_date="2026-11-04")
        delayed = self.client.post(
            reverse("kayd_store:customer_daily", args=[self.buyer.pk]),
            {"action": "delay", "account": self.cash.pk, "entry_date": "2026-11-04"},
            follow=True,
        )
        self.assertContains(delayed, "Delay")
        self.assertContains(delayed, "Deducted $3.00")
        self.assertFalse(
            self.buyer.daily_entries.filter(kind="missed", entry_date=date(2026, 11, 4)).exists()
        )
        self.buyer.refresh_from_db()
        self.assertEqual(self.buyer.pill_balance(), Decimal("8.00"))
        advance = self.buyer.daily_entries.get(notes="Advance · 2 days")
        self.assertEqual(advance.shillings, Decimal("6.00"))
        self.assertEqual(advance.days, 2)

    def test_three_days_advance_is_the_day_value_times_three(self):
        self._post(action="rate", daily_shillings="30000")
        self._post(
            action="deposit",
            amount="100.00",
            exchange_rate="11500",
            account=self.cash.pk,
            entry_date="2026-11-01",
        )
        advanced = self.client.post(
            reverse("kayd_store:customer_daily", args=[self.buyer.pk]),
            {
                "action": "advance",
                "days": "3",
                "account": self.cash.pk,
                "entry_date": "2026-11-02",
            },
            follow=True,
        )
        self.assertContains(advanced, "3 × 30,000 = 90,000 SLSh")
        self.assertContains(advanced, "Deducted $7.83 from Cash")
        take = self.buyer.daily_entries.get(kind="take")
        self.assertEqual(take.shillings, Decimal("90000.00"))
        self.assertEqual(take.amount, Decimal("7.83"))
        self.assertEqual(take.days, 3)
        self.cash.refresh_from_db()
        self.buyer.refresh_from_db()
        self.assertEqual(self.buyer.pill_balance(), Decimal("92.17"))
        self.assertEqual(self.cash.balance, Decimal("92.17"))
        self.assertEqual(self.buyer.current_balance, Decimal("0.00"))
        account_page = self.client.get(reverse("kayd_store:account_detail", args=[self.cash.pk]))
        self.assertContains(account_page, "$92.17")
        self.assertContains(account_page, "$7.83")
        self.assertNotContains(account_page, "SLSh")
        self.assertNotContains(account_page, "90,000")


class CustomerLoanTests(TestCase):
    def setUp(self):
        login_as_owner(self.client)
        self.client.get(reverse("kayd_store:account_list"))
        self.cash = Account.objects.get(name="Cash")
        self.buyer = Customer.objects.create(name="Cali", phone="061222333")

    def test_borrowed_money_is_added_to_his_account_and_leaves_cash(self):
        page = self.client.get(reverse("kayd_store:customer_detail", args=[self.buyer.pk]))
        self.assertContains(page, "He borrowed")
        self.assertContains(page, "Add to his account")
        saved = self.client.post(
            reverse("kayd_store:customer_lend", args=[self.buyer.pk]),
            {
                "amount": "20.00",
                "account": self.cash.pk,
                "entry_date": "2026-11-06",
                "notes": "He borrowed",
            },
            follow=True,
        )
        self.assertContains(saved, "Borrowed")
        self.assertContains(saved, "He took $20.00")
        self.buyer.refresh_from_db()
        self.cash.refresh_from_db()
        self.assertEqual(self.buyer.current_balance, Decimal("20.00"))
        self.assertEqual(self.cash.balance, Decimal("-20.00"))
        account_page = self.client.get(reverse("kayd_store:account_detail", args=[self.cash.pk]))
        self.assertContains(account_page, "Money given to customers")
        self.assertContains(account_page, "$20.00")
        statement = self.client.get(reverse("kayd_store:customer_statement", args=[self.buyer.pk]))
        self.assertContains(statement, "Money he borrowed")
        self.assertContains(statement, "$20.00")
        loan = self.buyer.loans.get()
        undone = self.client.post(
            reverse("kayd_store:customer_lend", args=[self.buyer.pk]),
            {"action": "undo", "loan": loan.pk},
            follow=True,
        )
        self.assertContains(undone, "Removed that borrowed amount")
        self.buyer.refresh_from_db()
        self.cash.refresh_from_db()
        self.assertEqual(self.buyer.current_balance, Decimal("0.00"))
        self.assertEqual(self.cash.balance, Decimal("0.00"))


class QuotationTests(TestCase):
    def setUp(self):
        login_as_owner(self.client)
        food = Category.objects.create(name="Food")
        self.sugar = Product.objects.create(
            name="Sugar",
            category=food,
            stock_unit="kg",
            package_unit="Bag",
            package_content=Decimal("50"),
            selling_price=Decimal("1.20"),
            stock_on_hand=Decimal("100"),
        )
        ProductSaleUnit.objects.create(
            product=self.sugar,
            quantity=Decimal("50"),
            selling_price=Decimal("40"),
        )

    def _post(self, **extra):
        data = {
            "customer": "",
            "customer_name": "Amina",
            "quote_date": "2026-11-09",
            "valid_until": "2026-11-16",
            "discount": "1.00",
            "notes": "Prices for this week",
            "items-TOTAL_FORMS": "1",
            "items-INITIAL_FORMS": "0",
            "items-MIN_NUM_FORMS": "0",
            "items-MAX_NUM_FORMS": "1000",
            "items-0-product": str(self.sugar.pk),
            "items-0-detail": "50 kg bag",
            "items-0-quantity": "2",
            "items-0-rate": "40",
            "items-0-DELETE": "",
        }
        data.update(extra)
        return self.client.post(reverse("kayd_store:quotation_create"), data)

    def test_quotation_prints_on_the_invoice_sheet_without_touching_stock(self):
        customer = Customer.objects.create(
            name="Amina",
            phone="061111222",
            address="Hargeisa",
        )
        response = self._post(customer=str(customer.pk), customer_name="")
        quote = Quotation.objects.get()
        self.assertRedirects(response, reverse("kayd_store:quotation_detail", args=[quote.pk]))
        self.assertEqual(quote.total, Decimal("79.00"))
        self.sugar.refresh_from_db()
        self.assertEqual(self.sugar.stock_on_hand, Decimal("100"))
        customer.refresh_from_db()
        self.assertEqual(customer.current_balance, Decimal("0.00"))
        self.assertEqual(Sale.objects.count(), 0)

        page = self.client.get(reverse("kayd_store:quotation_detail", args=[quote.pk]))
        self.assertContains(page, "QUOTATION")
        self.assertContains(page, "Amina")
        self.assertContains(page, "Hargeisa")
        self.assertContains(page, "50 kg bag")
        self.assertContains(page, "Prices for this week")
        self.assertContains(page, "Quotation total")
        self.assertContains(page, "$79.00")
        self.assertContains(page, 'class="sheet"')
        self.assertContains(page, "invoice-title")
        self.assertNotContains(page, "INVOICE")
        self.assertNotContains(page, "Account balance due")

        listing = self.client.get(reverse("kayd_store:quotation_list"))
        self.assertContains(listing, "Quotations")
        self.assertContains(listing, "Amina")
        self.assertContains(listing, "$79.00")

    def test_the_quote_form_lists_products_with_their_prices(self):
        oil = Product.objects.create(
            name="Saliid",
            brand="Sunrise",
            category=self.sugar.category,
            stock_unit="L",
            package_unit="Carton",
            package_content=Decimal("12"),
            selling_price=Decimal("2"),
        )
        ProductStockSize.objects.create(
            product=oil,
            label="5L",
            selling_price=Decimal("8"),
        )
        page = self.client.get(reverse("kayd_store:quotation_create"))
        self.assertContains(page, "Sugar — 50 kg $40")
        self.assertContains(page, "Saliid · Sunrise — 5L $8")
        self.assertContains(page, "data-quote-price")
        self.assertContains(page, "Search product…")

    def test_quotation_needs_a_name_and_a_product(self):
        missing_name = self._post(customer="", customer_name="")
        self.assertEqual(missing_name.status_code, 200)
        self.assertContains(missing_name, "Choose a customer or type a name.")
        self.assertFalse(Quotation.objects.exists())

        missing_product = self._post(**{"items-0-product": ""})
        self.assertEqual(missing_product.status_code, 200)
        self.assertContains(missing_product, "Choose a product.")
        self.assertFalse(Quotation.objects.exists())


class BulkImportTests(TestCase):
    def setUp(self):
        login_as_owner(self.client)

    def _upload(self, kind, payload, name=None):
        upload = SimpleUploadedFile(
            name or f"kayd-{kind}.xlsx",
            payload,
            content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        )
        return self.client.post(
            reverse("kayd_store:settings_import", args=[kind]),
            {"file": upload},
        )

    def test_settings_page_offers_three_sample_files(self):
        page = self.client.get(reverse("kayd_store:settings"))
        self.assertContains(page, "Users")
        self.assertContains(page, reverse("kayd_store:settings_users"))
        self.assertContains(page, "Bring in your lists")
        self.assertContains(page, reverse("kayd_store:settings_sample", args=["customers"]))
        self.assertContains(page, reverse("kayd_store:settings_sample", args=["suppliers"]))
        self.assertContains(page, reverse("kayd_store:settings_sample", args=["products"]))

    def test_users_page_lists_each_account(self):
        page = self.client.get(reverse("kayd_store:settings_users"))
        self.assertContains(page, "owner")
        self.assertContains(page, "Owner")
        self.assertContains(page, "Active")
        self.assertContains(page, "Add user")
        self.assertContains(page, "Sales, shift, quotations")
        self.assertContains(page, "Settings")

    def test_each_sample_imports_once_and_skips_the_second_time(self):
        from .bulk_import import sample_bytes

        customers = self._upload("customers", sample_bytes("customers"))
        self.assertRedirects(customers, reverse("kayd_store:settings"))
        self.assertEqual(Customer.objects.count(), 3)
        walk = Customer.objects.get(name="Walk Guest")
        self.assertTrue(walk.is_walk)
        owed = Customer.objects.get(name="Ahmed Ali")
        self.assertEqual(owed.opening_balance, Decimal("25.00"))
        self.assertFalse(owed.is_walk)

        again = self._upload("customers", sample_bytes("customers"))
        self.assertRedirects(again, reverse("kayd_store:settings"))
        self.assertEqual(Customer.objects.count(), 3)

        self._upload("suppliers", sample_bytes("suppliers"))
        self.assertEqual(Supplier.objects.count(), 2)
        sunrise = Supplier.objects.get(name="Sunrise Trading")
        self.assertEqual(sunrise.opening_balance, Decimal("100.00"))
        self._upload("suppliers", sample_bytes("suppliers"))
        self.assertEqual(Supplier.objects.count(), 2)

        self._upload("products", sample_bytes("products"))
        self.assertEqual(Product.objects.count(), 3)
        sugar = Product.objects.get(name="Sonkor")
        self.assertEqual(sugar.category.name, "Food")
        self.assertEqual(sugar.package_content, Decimal("50"))
        self.assertEqual(sugar.buy_cost, Decimal("45.00"))
        self.assertEqual(sugar.selling_price, Decimal("1.20"))
        self.assertEqual(sugar.cost_price, Decimal("0.90"))
        self.assertEqual(sugar.sale_units.get().quantity, Decimal("1"))
        self.assertEqual(sugar.sale_units.get().selling_price, Decimal("1.20"))
        self._upload("products", sample_bytes("products"))
        self.assertEqual(Product.objects.count(), 3)

    def test_a_bad_product_row_is_reported_and_the_good_row_is_kept(self):
        from io import BytesIO

        from openpyxl import Workbook

        book = Workbook()
        sheet = book.active
        sheet.title = "Products"
        sheet.append(
            [
                "name",
                "category",
                "brand",
                "stock_unit",
                "package_unit",
                "package_content",
                "buy_cost",
                "selling_price",
                "low_stock_min",
            ]
        )
        sheet.append(["Sonkor", "Food", "Hayat", "kg", "Bag", 50, 45, 1.2, 5])
        sheet.append(["Broken", "Food", "", "kg", "Bag", 0, 1, 1, ""])
        payload = BytesIO()
        book.save(payload)
        response = self._upload("products", payload.getvalue(), name="products.xlsx")
        self.assertEqual(response.status_code, 302)
        self.assertEqual(Product.objects.filter(name="Sonkor").count(), 1)
        self.assertFalse(Product.objects.filter(name="Broken").exists())
        page = self.client.get(reverse("kayd_store:settings"))
        self.assertContains(page, "package_content must be greater than zero")


class StaffUserTests(TestCase):
    def setUp(self):
        self.owner = login_as_owner(self.client)

    def test_owner_adds_a_cashier_and_that_cashier_is_blocked_elsewhere(self):
        from .models import StaffProfile

        form = self.client.get(reverse("kayd_store:settings_user_add"))
        self.assertContains(form, "Cashier")
        self.assertContains(form, "Manager")
        self.assertContains(form, "Accountant")

        saved = self.client.post(
            reverse("kayd_store:settings_user_add"),
            {
                "username": "cashier1",
                "first_name": "Amina",
                "password": "shop-lane-19",
                "password2": "shop-lane-19",
                "is_active": "1",
                "can_pos": "1",
                "can_customers": "1",
            },
        )
        self.assertRedirects(saved, reverse("kayd_store:settings_users"))
        person = get_user_model().objects.get(username="cashier1")
        self.assertFalse(person.is_staff)
        self.assertEqual(person.staff_profile.role, StaffProfile.CASHIER)
        self.assertTrue(person.staff_profile.can_pos)
        self.assertTrue(person.staff_profile.can_customers)
        self.assertFalse(person.staff_profile.can_reports)
        self.assertFalse(person.staff_profile.can_settings)

        self.client.force_login(person)
        home = self.client.get(reverse("kayd_store:dashboard"))
        self.assertContains(home, "Sales")
        self.assertContains(home, "Customers")
        self.assertNotContains(home, "Reports")
        self.assertNotContains(home, "Settings")
        blocked = self.client.get(reverse("kayd_store:reports"))
        self.assertEqual(blocked.status_code, 403)
        self.assertContains(blocked, "Not allowed", status_code=403)
        allowed = self.client.get(reverse("kayd_store:customer_list"))
        self.assertEqual(allowed.status_code, 200)

    def test_owner_can_edit_and_delete_a_cashier_but_not_himself(self):
        person = get_user_model().objects.create_user(username="cashier2", password="shop-lane-19")
        changed = self.client.post(
            reverse("kayd_store:settings_user_edit", args=[person.pk]),
            {
                "username": "cashier2",
                "first_name": "Hodan",
                "is_active": "1",
                "can_pos": "1",
                "can_expenses": "1",
                "can_accounts": "1",
                "can_reports": "1",
            },
        )
        self.assertRedirects(changed, reverse("kayd_store:settings_users"))
        person.refresh_from_db()
        person.staff_profile.refresh_from_db()
        self.assertEqual(person.first_name, "Hodan")
        self.assertTrue(person.staff_profile.can_reports)
        self.assertFalse(person.staff_profile.can_customers)

        kept = self.client.post(reverse("kayd_store:settings_user_delete", args=[self.owner.pk]))
        self.assertRedirects(kept, reverse("kayd_store:settings_users"))
        self.assertTrue(get_user_model().objects.filter(pk=self.owner.pk).exists())

        removed = self.client.post(reverse("kayd_store:settings_user_delete", args=[person.pk]))
        self.assertRedirects(removed, reverse("kayd_store:settings_users"))
        self.assertFalse(get_user_model().objects.filter(username="cashier2").exists())

    def test_a_cashier_cannot_open_the_user_list(self):
        person = get_user_model().objects.create_user(username="cashier3", password="shop-lane-19")
        self.client.force_login(person)
        page = self.client.get(reverse("kayd_store:settings_users"))
        self.assertEqual(page.status_code, 403)
        self.assertContains(page, "Not allowed", status_code=403)

    def test_an_inactive_account_is_sent_to_login(self):
        person = get_user_model().objects.create_user(
            username="cashier4",
            password="shop-lane-19",
            is_active=False,
        )
        self.client.force_login(person)
        page = self.client.get(reverse("kayd_store:dashboard"))
        self.assertEqual(page.status_code, 302)
        self.assertTrue(page.url.startswith(reverse("kayd_store:login")))


class ProgressiveWebAppTests(TestCase):
    def test_manifest_service_worker_and_offline_page_are_public(self):
        manifest = self.client.get(reverse("kayd_store:pwa_manifest"))
        worker = self.client.get(reverse("kayd_store:pwa_service_worker"))
        offline = self.client.get(reverse("kayd_store:pwa_offline"))
        self.assertEqual(manifest.status_code, 200)
        self.assertContains(manifest, "Kayd Store")
        self.assertContains(manifest, "standalone")
        self.assertEqual(worker.status_code, 200)
        self.assertEqual(worker["Service-Worker-Allowed"], "/")
        self.assertContains(worker, "kayd-store-shell-v1")
        self.assertEqual(offline.status_code, 200)
        self.assertContains(offline, "POS charging is not available offline")

    def test_dashboard_keeps_sales_and_shows_money_cards(self):
        login_as_owner(self.client)
        page = self.client.get(reverse("kayd_store:dashboard"))
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, "Sales today")
        self.assertContains(page, "Daily revenue")
        self.assertContains(page, "Expenses")
        self.assertContains(page, "Profit")
        self.assertContains(page, "Inventory")
        self.assertContains(page, "Customer debts")
        self.assertContains(page, "nav-toggle")

