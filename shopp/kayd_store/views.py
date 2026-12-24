from datetime import date, timedelta
from decimal import Decimal, InvalidOperation
from uuid import uuid4

from django.contrib import messages
from django.contrib.auth import login, logout
from django.contrib.auth import get_user_model
from django.contrib.auth.decorators import login_not_required
from django.contrib.auth.password_validation import validate_password
from django.contrib.auth.forms import AuthenticationForm
from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Case, Count, F, ProtectedError, Q as models_Q, Sum, When
from django.contrib.staticfiles.finders import find as find_static
from django.http import Http404, HttpResponse, HttpResponseRedirect, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST

from .bulk_import import KINDS, import_workbook, sample_bytes
from .forms import (
    AccountForm,
    CategoryForm,
    CustomerForm,
    CustomerPaymentForm,
    ExpenseForm,
    PaymentAccountsForm,
    ProductForm,
    ProductSaleUnitFormSet,
    ProductStockSizeFormSet,
    PurchaseForm,
    PurchaseItemFormSet,
    SaleForm,
    SaleItemFormSet,
    QuotationForm,
    QuotationItemFormSet,
    ShopSignupForm,
    StockBatchForm,
    SupplierProductsForm,
    SupplierReceiptForm,
    StockAdjustForm,
    SubcategoryForm,
    SupplierForm,
)
from .models import (
    SHOP_ACCOUNTS,
    Account,
    Category,
    Customer,
    CustomerDailyEntry,
    CustomerDailyPlan,
    CustomerLoan,
    CustomerPayment,
    Expense,
    Payment,
    PaymentSms,
    Product,
    ProductSaleUnit,
    ProductStockSize,
    Purchase,
    Quotation,
    Sale,
    SaleItem,
    SizeCarton,
    SalePayment,
    SaleStockUse,
    Shift,
    StaffProfile,
    StockBatch,
    SupplierProduct,
    Subcategory,
    Supplier,
    consume_batches,
    stock_lots,
    ensure_shop_accounts,
    restore_item_content,
    restore_sale_stock,
    get_shop_settings,
    get_staff_profile,
    charge_one_rate,
    deposit_pots,
    money,
    pill_rate_pots,
    shillings_remaining,
    shillings_text,
    trim,
    user_can,
)
from .payment_sms import (
    claim_pending_for_splits,
    inbox_token_ok,
    pending_sms,
    receive_payment_sms,
    sms_inbox_token,
    sms_payload,
)


def _safe_next(request, candidate):
    if candidate and url_has_allowed_host_and_scheme(
        candidate,
        allowed_hosts={request.get_host()},
        require_https=request.is_secure(),
    ):
        return candidate
    return ""


def _static_text(relative_path):
    found = find_static(relative_path)
    if not found:
        raise Http404("Missing static file.")
    with open(found, encoding="utf-8") as handle:
        return handle.read()


@login_not_required
def pwa_manifest(request):
    response = HttpResponse(
        _static_text("kayd_store/manifest.webmanifest"),
        content_type="application/manifest+json",
    )
    response["Cache-Control"] = "no-cache"
    return response


@login_not_required
def pwa_service_worker(request):
    response = HttpResponse(
        _static_text("kayd_store/sw.js"),
        content_type="application/javascript",
    )
    response["Service-Worker-Allowed"] = "/"
    response["Cache-Control"] = "no-cache"
    return response


@login_not_required
def pwa_offline(request):
    return render(request, "kayd_store/offline.html")


@login_not_required
def shop_login(request):
    if request.user.is_authenticated:
        return redirect("kayd_store:dashboard")
    form = AuthenticationForm(request, data=request.POST or None)
    if request.method == "POST" and form.is_valid():
        login(request, form.get_user())
        next_url = _safe_next(request, request.POST.get("next"))
        return redirect(next_url or "kayd_store:dashboard")
    return render(
        request,
        "kayd_store/login.html",
        {"form": form, "next": request.POST.get("next") or request.GET.get("next", "")},
    )


@login_not_required
def shop_signup(request):
    if request.user.is_authenticated:
        return redirect("kayd_store:dashboard")
    form = ShopSignupForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        with transaction.atomic():
            user = form.save()
            StaffProfile.objects.create(
                user=user,
                role=StaffProfile.CASHIER,
                can_pos=True,
            )
        login(request, user)
        return redirect("kayd_store:dashboard")
    return render(request, "kayd_store/signup.html", {"form": form})


@require_POST
def shop_logout(request):
    logout(request)
    return redirect("kayd_store:login")


def _model_form(request, form_class, title, template, success_url_name, success_message, instance=None, needs_setup=False):
    if needs_setup:
        return render(request, template, {"title": title, "needs_setup": True})
    form = form_class(request.POST or None, instance=instance)
    if request.method == "POST" and form.is_valid():
        form.save()
        messages.success(request, success_message)
        return redirect(success_url_name)
    return render(
        request,
        template,
        {"form": form, "title": title, "needs_setup": False},
    )


def category_list(request):
    categories = Category.objects.annotate(subcategory_count=Count("subcategories"))
    return render(request, "kayd_store/category_list.html", {"categories": categories})


def category_create(request):
    return _model_form(
        request,
        CategoryForm,
        "Add category",
        "kayd_store/form.html",
        "kayd_store:category_list",
        "Category saved.",
    )


def category_edit(request, pk):
    category = get_object_or_404(Category, pk=pk)
    return _model_form(
        request,
        CategoryForm,
        "Edit category",
        "kayd_store/form.html",
        "kayd_store:category_list",
        "Category saved.",
        instance=category,
    )


@require_POST
def category_delete(request, pk):
    category = get_object_or_404(Category, pk=pk)
    if category.subcategories.exists():
        messages.error(request, "This category still has subcategories.")
    else:
        category.delete()
        messages.success(request, "Category deleted.")
    return redirect("kayd_store:category_list")


def subcategory_list(request):
    subcategories = Subcategory.objects.select_related("category").annotate(
        product_count=Count("products")
    )
    category_id = request.GET.get("category", "")
    if category_id.isdigit():
        subcategories = subcategories.filter(category_id=category_id)
    return render(
        request,
        "kayd_store/subcategory_list.html",
        {
            "subcategories": subcategories,
            "categories": Category.objects.all(),
            "selected_category": category_id,
        },
    )


def subcategory_create(request):
    return _model_form(
        request,
        SubcategoryForm,
        "Add subcategory",
        "kayd_store/form.html",
        "kayd_store:subcategory_list",
        "Subcategory saved.",
        needs_setup=not Category.objects.exists(),
    )


def subcategory_edit(request, pk):
    subcategory = get_object_or_404(Subcategory, pk=pk)
    return _model_form(
        request,
        SubcategoryForm,
        "Edit subcategory",
        "kayd_store/form.html",
        "kayd_store:subcategory_list",
        "Subcategory saved.",
        instance=subcategory,
    )


@require_POST
def subcategory_delete(request, pk):
    subcategory = get_object_or_404(Subcategory, pk=pk)
    if subcategory.products.exists():
        messages.error(request, "This subcategory still has products.")
    else:
        subcategory.delete()
        messages.success(request, "Subcategory deleted.")
    return redirect("kayd_store:subcategory_list")


def _advance_covers(customer, day):
    """True when an earlier advance already paid for this day."""
    window_start = day - timedelta(days=60)
    covers = customer.daily_entries.filter(
        kind=CustomerDailyEntry.TAKE,
        days__gt=1,
        entry_date__lt=day,
        entry_date__gte=window_start,
    )
    for entry in covers:
        if entry.entry_date + timedelta(days=entry.days) > day:
            return True
    return False


def _apply_auto_takes(customer):
    """Take the daily amount for each day since auto was turned on.

    A day already taken, or marked didn't come, is left alone.
    """
    with transaction.atomic():
        customer = Customer.objects.select_for_update().get(pk=customer.pk)
        plan = CustomerDailyPlan.objects.filter(customer=customer).first()
        if plan is None or plan.take_mode != CustomerDailyPlan.AUTO or not plan.auto_since:
            return 0
        daily = money(plan.daily_shillings)
        if daily <= 0:
            return 0
        today = timezone.localdate()
        day = plan.auto_since
        made = 0
        while day <= today and made < 90:
            already = (
                customer.daily_entries.filter(
                    entry_date=day,
                    kind__in=(CustomerDailyEntry.TAKE, CustomerDailyEntry.MISSED),
                ).exists()
                or _advance_covers(customer, day)
            )
            if not already:
                try:
                    _give_shillings(customer, day, daily, None, "Auto")
                except ValidationError:
                    break
                made += 1
            day += timedelta(days=1)
        return made


def _apply_all_auto_takes():
    notes = []
    plans = CustomerDailyPlan.objects.filter(take_mode=CustomerDailyPlan.AUTO).select_related(
        "customer"
    )
    for plan in plans:
        made = _apply_auto_takes(plan.customer)
        if made:
            notes.append(f"{plan.customer.name} · {made} day{'' if made == 1 else 's'}")
    return notes


def dashboard(request):
    ensure_shop_accounts()
    auto_notes = _apply_all_auto_takes()
    if auto_notes:
        messages.success(request, "Auto take: " + ", ".join(auto_notes) + ".")
    today = date.today()
    yesterday = today - timedelta(days=1)
    hour = timezone.localtime().hour
    if hour < 12:
        greeting = "Good morning"
    elif hour < 17:
        greeting = "Good afternoon"
    else:
        greeting = "Good evening"

    sales_today = (
        Sale.objects.filter(sale_date=today)
        .select_related("account", "customer")
        .prefetch_related("payments__account")
    )
    sales_yesterday = Sale.objects.filter(sale_date=yesterday)
    expenses_today = Expense.objects.filter(expense_date=today)
    supplier_payments_today = Payment.objects.filter(payment_date=today)
    purchases_today = Purchase.objects.filter(purchase_date=today)

    sales_total = money(sales_today.aggregate(total=Sum("total"))["total"])
    sales_paid = money(sales_today.aggregate(total=Sum("amount_paid"))["total"])
    sales_count = sales_today.count()
    y_sales_total = money(sales_yesterday.aggregate(total=Sum("total"))["total"])
    y_sales_count = sales_yesterday.count()
    expense_total = money(expenses_today.aggregate(total=Sum("amount"))["total"])
    supplier_payment_total = money(
        supplier_payments_today.aggregate(total=Sum("amount"))["total"]
    )
    purchase_count = purchases_today.count()
    y_purchase_count = Purchase.objects.filter(purchase_date=yesterday).count()

    def _pct_change(current, previous):
        current = Decimal(current or 0)
        previous = Decimal(previous or 0)
        if previous == 0:
            if current == 0:
                return None
            return Decimal("100")
        return ((current - previous) / previous * Decimal("100")).quantize(
            Decimal("0.1")
        )

    sales_change = _pct_change(sales_total, y_sales_total)
    orders_change = _pct_change(sales_count, y_sales_count)
    purchase_change = _pct_change(purchase_count, y_purchase_count)

    accounts = []
    for account in _shop_accounts():
        sale_in = money(
            SalePayment.objects.filter(
                account=account, sale__sale_date=today
            ).aggregate(total=Sum("amount"))["total"]
        )
        customer_in = money(
            CustomerPayment.objects.filter(
                account=account, payment_date=today
            ).aggregate(total=Sum("amount"))["total"]
        )
        pill_in = money(
            CustomerDailyEntry.objects.filter(
                account=account,
                kind=CustomerDailyEntry.DEPOSIT,
                entry_date=today,
            ).aggregate(total=Sum("amount"))["total"]
        )
        paid_in = money(sale_in + customer_in + pill_in)
        accounts.append(
            {
                "account": account,
                "paid_in": paid_in,
                "balance": account.balance,
            }
        )

    week_start = today - timedelta(days=6)
    week_sales = {
        row["sale_date"]: money(row["total"])
        for row in (
            Sale.objects.filter(sale_date__gte=week_start, sale_date__lte=today)
            .values("sale_date")
            .annotate(total=Sum("total"))
        )
    }
    week_chart = []
    max_day = money(0)
    for offset in range(7):
        day = week_start + timedelta(days=offset)
        total = week_sales.get(day, money(0))
        if total > max_day:
            max_day = total
        week_chart.append({"date": day, "total": total, "label": day.strftime("%a")})
    for row in week_chart:
        if max_day > 0:
            row["pct"] = int((row["total"] / max_day) * 100)
        else:
            row["pct"] = 0

    low_stock = []
    for product in Product.objects.select_related("category").order_by("stock_on_hand", "name"):
        if not product.is_low_stock():
            continue
        level = "critical" if product.buy_units_on_hand() <= 0 else "low"
        low_stock.append({"product": product, "level": level})
    expiring_count = sum(
        1
        for batch in StockBatch.objects.filter(
            expiry_date__isnull=False, quantity_left__gt=0
        )
        if batch.expiry_alert()
    )
    alert_count = len(low_stock) + expiring_count + len(due_reminders())

    customers_due = []
    customer_debt_total = money(0)
    for customer in Customer.objects.order_by("name"):
        balance = customer.current_balance
        if balance <= 0:
            continue
        customer_debt_total += balance
        if len(customers_due) < 5:
            customers_due.append(customer)
    suppliers_due = [
        supplier
        for supplier in Supplier.objects.order_by("name")
        if supplier.current_balance > 0
    ][:5]
    shop = get_shop_settings()
    recent_sales = list(
        Sale.objects.select_related("account", "customer")
        .prefetch_related("payments__account")
        .order_by("-sale_date", "-id")[:8]
    )

    return render(
        request,
        "kayd_store/dashboard.html",
        {
            "today": today,
            "now": timezone.localtime(),
            "greeting": greeting,
            "shop_name": shop.shop_name,
            "alert_count": alert_count,
            "sales_count": sales_count,
            "sales_total": sales_total,
            "sales_paid": sales_paid,
            "sales_change": sales_change,
            "orders_change": orders_change,
            "purchase_count": purchase_count,
            "purchase_change": purchase_change,
            "expense_total": expense_total,
            "supplier_payment_total": supplier_payment_total,
            "net_in": money(sales_paid - expense_total - supplier_payment_total),
            "accounts": accounts,
            "week_chart": week_chart,
            "week_total": money(sum((row["total"] for row in week_chart), Decimal("0"))),
            "low_stock": low_stock[:4],
            "low_stock_count": len(low_stock),
            "customers_due": customers_due,
            "customer_debt_total": customer_debt_total,
            "suppliers_due": suppliers_due,
            "recent_sales": recent_sales,
            "product_count": Product.objects.count(),
            "customer_count": Customer.objects.count(),
            "supplier_count": Supplier.objects.count(),
        },
    )


def _parse_report_date(raw, fallback):
    raw = (raw or "").strip()
    if not raw:
        return fallback
    try:
        return date.fromisoformat(raw)
    except ValueError:
        return fallback


def _report_period(request):
    """Return (start, end, period_key, label) for report filters."""
    today = date.today()
    period = (request.GET.get("period") or "daily").strip().lower()
    if period not in {"daily", "weekly", "monthly", "yearly", "custom"}:
        period = "daily"

    if period == "daily":
        return today, today, period, "Today"
    if period == "weekly":
        start = today - timedelta(days=today.weekday())
        return start, today, period, "This week"
    if period == "monthly":
        start = today.replace(day=1)
        return start, today, period, "This month"
    if period == "yearly":
        start = today.replace(month=1, day=1)
        return start, today, period, "This year"

    start = _parse_report_date(request.GET.get("start"), today.replace(day=1))
    end = _parse_report_date(request.GET.get("end"), today)
    if start > end:
        start, end = end, start
    label = f"{start.isoformat()} to {end.isoformat()}"
    return start, end, period, label


def _debt_since(events):
    """Date the running balance last rose above zero. Charges before payments on the same day."""
    running = money(0)
    since = None
    for when, delta in events:
        before = running
        running = money(running + delta)
        if before <= 0 and running > 0:
            since = when
        elif running <= 0:
            since = None
    return since


def _customer_money_facts(customer, today=None):
    today = today or date.today()
    events = []
    if customer.opening_balance:
        events.append((timezone.localtime(customer.created_at).date(), customer.opening_balance))
    last = None
    for sale in customer.sales.all():
        if sale.due > 0:
            events.append((sale.sale_date, sale.due))
        if sale.amount_paid > 0:
            candidate = (sale.sale_date, 0, sale.pk, sale.amount_paid, "Paid on the sale")
            if last is None or candidate[:3] > last[:3]:
                last = candidate
    for payment in customer.payments.all():
        events.append((payment.payment_date, -payment.amount))
        where = payment.account.name if payment.account_id else ""
        candidate = (payment.payment_date, 1, payment.pk, payment.amount, where)
        if last is None or candidate[:3] > last[:3]:
            last = candidate
    for loan in customer.loans.all():
        events.append((loan.loan_date, loan.amount))
    events.sort(key=lambda row: (row[0], 0 if row[1] > 0 else 1))
    since = _debt_since(events)
    return {
        "name": customer.name,
        "phone": customer.phone,
        "since": since,
        "days": (today - since).days if since else 0,
        "last_paid_on": last[0] if last else None,
        "last_paid_amount": last[3] if last else None,
        "last_paid_where": last[4] if last else "",
    }


def _people_who_owe_you():
    today = date.today()
    rows = []
    customers = Customer.objects.prefetch_related("sales", "payments__account").order_by("name")
    for customer in customers:
        balance = customer.current_balance
        if balance <= 0:
            continue
        facts = _customer_money_facts(customer, today)
        rows.append(
            {
                "customer": customer,
                "balance": balance,
                "url": reverse("kayd_store:customer_detail", args=[customer.pk]),
                "statement_url": reverse("kayd_store:customer_statement", args=[customer.pk]),
                **facts,
            }
        )
    rows.sort(key=lambda row: (-row["days"], row["name"].lower()))
    return rows


def _people_you_owe():
    today = date.today()
    rows = []
    suppliers = Supplier.objects.prefetch_related("purchases", "batches", "payments").order_by("name")
    for supplier in suppliers:
        balance = supplier.current_balance
        if balance <= 0:
            continue
        events = []
        for purchase in supplier.purchases.all():
            events.append((purchase.purchase_date, purchase.total))
        for batch in supplier.batches.all():
            if batch.purchase_id:
                continue
            events.append((batch.purchased_on, batch.line_total))
        for payment in supplier.payments.all():
            events.append((payment.payment_date, -payment.amount))
        events.sort(key=lambda row: (row[0], 0 if row[1] > 0 else 1))
        since = _debt_since(events)
        rows.append(
            {
                "name": supplier.name,
                "phone": supplier.phone,
                "balance": balance,
                "days": (today - since).days if since else 0,
                "since": since,
                "url": reverse("kayd_store:supplier_account", args=[supplier.pk]),
            }
        )
    rows.sort(key=lambda row: (-row["days"], row["name"].lower()))
    return rows


def due_reminders():
    """Customers whose reminder day has arrived and who still owe money."""
    today = date.today()
    rows = []
    customers = (
        Customer.objects.filter(remind_on__isnull=False, remind_on__lte=today)
        .prefetch_related("sales", "payments__account")
        .order_by("remind_on", "name")
    )
    for customer in customers:
        balance = customer.current_balance
        if balance <= 0:
            continue
        facts = _customer_money_facts(customer, today)
        rows.append(
            {
                "customer": customer,
                "balance": balance,
                "statement_url": reverse("kayd_store:customer_statement", args=[customer.pk]),
                **facts,
            }
        )
    return rows


def _batch_content(batch):
    """Bottles inside the buy unit stored on this lot."""
    if batch.pack_size:
        return Decimal(batch.pack_size)
    size = batch.stock_size
    if size is not None and size.pieces_per_carton > 1:
        return Decimal(size.pieces_per_carton)
    content = batch.product.package_content or Decimal("1")
    if content <= 0:
        return Decimal("1")
    return Decimal(content)


def _cogs_for_period(start, end):
    items = (
        SaleItem.objects.filter(sale__sale_date__gte=start, sale__sale_date__lte=end)
        .select_related("product")
        .prefetch_related("batch_uses__batch__product", "batch_uses__batch__stock_size")
    )
    total = Decimal("0")
    for item in items:
        covered = Decimal("0")
        for use in item.batch_uses.all():
            content = _batch_content(use.batch)
            total += Decimal(use.quantity) * (Decimal(use.batch.cost) / content)
            covered += Decimal(use.quantity)
        rest = Decimal(item.stock_taken) - covered
        if rest > 0:
            total += rest * Decimal(item.product.cost_price)
    return money(total)


def _inventory_value():
    total = Decimal("0")
    covered = {}
    batches = StockBatch.objects.filter(quantity_left__gt=0).select_related("product", "stock_size")
    for batch in batches:
        content = _batch_content(batch)
        total += Decimal(batch.quantity_left) * (Decimal(batch.cost) / content)
        covered[batch.product_id] = covered.get(batch.product_id, Decimal("0")) + Decimal(batch.quantity_left)
    for product in Product.objects.all():
        extra = Decimal(product.stock_on_hand) - covered.get(product.pk, Decimal("0"))
        if extra > 0:
            total += extra * Decimal(product.cost_price)
    return money(total)


def alert_total():
    low = sum(1 for product in Product.objects.all() if product.is_low_stock())
    expiring = sum(
        1
        for batch in StockBatch.objects.filter(expiry_date__isnull=False, quantity_left__gt=0)
        if batch.expiry_alert()
    )
    return low + expiring + len(due_reminders())


def _loan_total(start, end, account=None):
    loans = CustomerLoan.objects.filter(loan_date__gte=start, loan_date__lte=end)
    if account is not None:
        loans = loans.filter(account=account)
    return money(loans.aggregate(total=Sum("amount"))["total"])


def _pill_totals(start, end, account=None):
    deposits = CustomerDailyEntry.objects.filter(
        kind=CustomerDailyEntry.DEPOSIT,
        entry_date__gte=start,
        entry_date__lte=end,
    )
    takes = CustomerDailyEntry.objects.filter(
        kind=CustomerDailyEntry.TAKE,
        entry_date__gte=start,
        entry_date__lte=end,
    )
    if account is not None:
        deposits = deposits.filter(account=account)
        takes = takes.filter(account=account)
    return (
        money(deposits.aggregate(total=Sum("amount"))["total"]),
        money(takes.aggregate(total=Sum("amount"))["total"]),
    )


def reports(request):
    ensure_shop_accounts()
    start, end, period, label = _report_period(request)

    sales = (
        Sale.objects.filter(sale_date__gte=start, sale_date__lte=end)
        .select_related("account", "customer")
        .prefetch_related("payments__account", "items__product")
        .order_by("-sale_date", "-id")
    )
    purchases = (
        Purchase.objects.filter(purchase_date__gte=start, purchase_date__lte=end)
        .select_related("supplier")
        .prefetch_related("items__product")
        .order_by("-purchase_date", "-id")
    )
    batches = (
        StockBatch.objects.filter(purchase__isnull=True, purchased_on__gte=start, purchased_on__lte=end)
        .select_related("product", "supplier")
        .order_by("-purchased_on", "-id")
    )
    expenses = (
        Expense.objects.filter(expense_date__gte=start, expense_date__lte=end)
        .select_related("account")
        .order_by("-expense_date", "-id")
    )
    supplier_payments = (
        Payment.objects.filter(payment_date__gte=start, payment_date__lte=end)
        .select_related("account", "supplier", "purchase")
        .order_by("-payment_date", "-id")
    )
    customer_payments = (
        CustomerPayment.objects.filter(payment_date__gte=start, payment_date__lte=end)
        .select_related("account", "customer")
        .order_by("-payment_date", "-id")
    )

    sales_total = money(sales.aggregate(total=Sum("total"))["total"])
    sales_paid = money(sales.aggregate(total=Sum("amount_paid"))["total"])
    sales_credit = money(sales_total - sales_paid)
    purchase_total = money(purchases.aggregate(total=Sum("total"))["total"]) + money(
        sum((batch.line_total for batch in batches), Decimal("0"))
    )
    expense_total = money(expenses.aggregate(total=Sum("amount"))["total"])
    supplier_paid_total = money(
        supplier_payments.aggregate(total=Sum("amount"))["total"]
    )
    customer_paid_total = money(
        customer_payments.aggregate(total=Sum("amount"))["total"]
    )
    pill_in_total, pill_out_total = _pill_totals(start, end)
    loan_total = _loan_total(start, end)
    net_cash = money(
        sales_paid
        + customer_paid_total
        + pill_in_total
        - expense_total
        - supplier_paid_total
        - pill_out_total
        - loan_total
    )

    account_rows = []
    for account in _shop_accounts():
        sale_in = money(
            SalePayment.objects.filter(
                account=account,
                sale__sale_date__gte=start,
                sale__sale_date__lte=end,
            ).aggregate(total=Sum("amount"))["total"]
        )
        cust_in = money(
            CustomerPayment.objects.filter(
                account=account,
                payment_date__gte=start,
                payment_date__lte=end,
            ).aggregate(total=Sum("amount"))["total"]
        )
        expense_out = money(
            Expense.objects.filter(
                account=account,
                expense_date__gte=start,
                expense_date__lte=end,
            ).aggregate(total=Sum("amount"))["total"]
        )
        supplier_out = money(
            Payment.objects.filter(
                account=account,
                payment_date__gte=start,
                payment_date__lte=end,
            ).aggregate(total=Sum("amount"))["total"]
        )
        pill_in, pill_out = _pill_totals(start, end, account)
        loan_out = _loan_total(start, end, account)
        account_rows.append(
            {
                "account": account,
                "in": money(sale_in + cust_in + pill_in),
                "out": money(expense_out + supplier_out + pill_out + loan_out),
                "net": money(
                    sale_in + cust_in + pill_in - expense_out - supplier_out - pill_out - loan_out
                ),
            }
        )

    top_products = (
        SaleItem.objects.filter(
            sale__sale_date__gte=start,
            sale__sale_date__lte=end,
        )
        .values("product_id", "product__name", "product__stock_unit")
        .annotate(
            lines=Count("id"),
            qty=Sum(F("quantity") * F("count")),
            revenue=Sum("line_total"),
        )
        .order_by("-revenue")[:12]
    )
    top_product_rows = [
        {
            "name": row["product__name"],
            "unit": row["product__stock_unit"],
            "qty": trim(row["qty"] or 0),
            "revenue": money(row["revenue"]),
            "lines": row["lines"],
        }
        for row in top_products
    ]

    shop = get_shop_settings()
    return render(
        request,
        "kayd_store/reports.html",
        {
            "period": period,
            "period_label": label,
            "start": start,
            "end": end,
            "sales": sales[:100],
            "sales_count": sales.count(),
            "sales_total": sales_total,
            "sales_paid": sales_paid,
            "sales_credit": sales_credit,
            "purchases": purchases[:50],
            "batches": batches[:50],
            "purchase_count": purchases.count() + batches.count(),
            "purchase_total": purchase_total,
            "expenses": expenses[:50],
            "expense_count": expenses.count(),
            "expense_total": expense_total,
            "supplier_payments": supplier_payments[:50],
            "supplier_paid_total": supplier_paid_total,
            "customer_payments": customer_payments[:50],
            "customer_paid_total": customer_paid_total,
            "net_cash": net_cash,
            "pill_out_total": pill_out_total,
            "daily_cash_count": CustomerDailyEntry.objects.filter(
                kind=CustomerDailyEntry.TAKE,
                entry_date__gte=start,
                entry_date__lte=end,
            ).count(),
            "account_rows": account_rows,
            "top_products": top_product_rows,
            "shop_name": shop.shop_name,
            "shop_phone": shop.shop_phone,
            "generated_at": timezone.localtime(),
            "report_query": _report_query(period, start, end),
        },
    )


def report_income(request):
    start, end, period, label = _report_period(request)
    sales = Sale.objects.filter(sale_date__gte=start, sale_date__lte=end)
    revenue = money(sales.aggregate(total=Sum("total"))["total"])
    cogs = _cogs_for_period(start, end)
    gross = money(revenue - cogs)
    expenses = money(
        Expense.objects.filter(expense_date__gte=start, expense_date__lte=end).aggregate(
            total=Sum("amount")
        )["total"]
    )
    net = money(gross - expenses)
    shop = get_shop_settings()
    return render(
        request,
        "kayd_store/statement.html",
        {
            "mode": "income",
            "title": "Income statement",
            "period_label": label,
            "start": start,
            "end": end,
            "period": period,
            "report_query": _report_query(period, start, end),
            "revenue": revenue,
            "cogs": cogs,
            "gross": gross,
            "expenses": expenses,
            "net": net,
            "shop_name": shop.shop_name,
        },
    )


def report_balance(request):
    ensure_shop_accounts()
    accounts = list(_shop_accounts())
    cash = money(sum((account.balance for account in accounts), Decimal("0")))
    inventory = _inventory_value()
    receivables = _people_who_owe_you()
    payables = _people_you_owe()
    owed_to_you = money(sum((row["balance"] for row in receivables), Decimal("0")))
    you_owe = money(sum((row["balance"] for row in payables), Decimal("0")))
    assets = money(cash + inventory + owed_to_you)
    equity = money(assets - you_owe)
    shop = get_shop_settings()
    return render(
        request,
        "kayd_store/statement.html",
        {
            "mode": "balance",
            "title": "Balance sheet",
            "shop_name": shop.shop_name,
            "today": date.today(),
            "accounts": accounts,
            "cash": cash,
            "inventory": inventory,
            "owed_to_you": owed_to_you,
            "you_owe": you_owe,
            "assets": assets,
            "equity": equity,
        },
    )


def report_receivable(request):
    rows = _people_who_owe_you()
    return render(
        request,
        "kayd_store/statement.html",
        {
            "mode": "receivable",
            "title": "Lacagta aan customers-ka ku leenahay",
            "rows": rows,
            "total": money(sum((row["balance"] for row in rows), Decimal("0"))),
            "today": date.today(),
        },
    )


def report_payable(request):
    rows = _people_you_owe()
    return render(
        request,
        "kayd_store/statement.html",
        {
            "mode": "payable",
            "title": "Lacagta ay inagu leeyihiin suppliers-ku",
            "rows": rows,
            "total": money(sum((row["balance"] for row in rows), Decimal("0"))),
            "today": date.today(),
        },
    )


def _report_query(period, start, end):
    return f"period={period}&start={start.isoformat()}&end={end.isoformat()}"


def report_section(request, kind):
    titles = {
        "sales": "Sales",
        "credit": "Credit sales",
        "purchases": "Purchases",
        "expenses": "Expenses",
        "supplier": "Supplier paid",
        "customer": "Customer paid",
        "net": "Net cash",
        "deposits": "Deposit cash",
        "daily_cash": "Daily cash bill",
        "bills": "Bills out and in",
    }
    if kind not in titles:
        return redirect("kayd_store:reports")
    ensure_shop_accounts()
    start, end, period, label = _report_period(request)
    query = _report_query(period, start, end)
    sales = (
        Sale.objects.filter(sale_date__gte=start, sale_date__lte=end)
        .select_related("account", "customer")
        .prefetch_related("payments__account", "items__product")
        .order_by("-sale_date", "-id")
    )
    context = {
        "kind": kind,
        "title": titles[kind],
        "period_label": label,
        "start": start,
        "end": end,
        "report_query": query,
        "rows": [],
        "groups": [],
        "total": money(0),
    }
    if kind in {"sales", "credit"}:
        rows = []
        total = Decimal("0")
        for sale in sales:
            if kind == "credit" and sale.due <= 0:
                continue
            amount = sale.due if kind == "credit" else sale.total
            total += amount
            rows.append(
                {
                    "url": reverse("kayd_store:pos_detail", args=[sale.pk]),
                    "title": sale.customer.name if sale.customer_id else "Walk-in",
                    "when": sale.sale_date,
                    "meta": sale.payment_label,
                    "amount": amount,
                    "paid": sale.amount_paid,
                    "due": sale.due,
                    "total": sale.total,
                    "lines": [
                        {
                            "name": item.product.name,
                            "detail": item.sold_label(),
                            "amount": item.line_total,
                        }
                        for item in sale.items.all()
                    ],
                }
            )
        context["rows"] = rows
        context["total"] = money(total)
    elif kind == "purchases":
        rows = []
        total = Decimal("0")
        purchases = (
            Purchase.objects.filter(purchase_date__gte=start, purchase_date__lte=end)
            .select_related("supplier")
            .prefetch_related("items__product")
            .order_by("-purchase_date", "-id")
        )
        for purchase in purchases:
            total += purchase.total
            rows.append(
                {
                    "url": reverse("kayd_store:purchase_detail", args=[purchase.pk]),
                    "title": purchase.supplier.name if purchase.supplier_id else "No supplier",
                    "when": purchase.purchase_date,
                    "meta": "Purchase order",
                    "amount": purchase.total,
                    "lines": [
                        {
                            "name": item.product.name,
                            "detail": f"{trim(item.quantity)} {item.unit}",
                            "amount": item.line_total,
                        }
                        for item in purchase.items.all()
                    ],
                }
            )
        batches = (
            StockBatch.objects.filter(purchase__isnull=True, purchased_on__gte=start, purchased_on__lte=end)
            .select_related("product", "supplier")
            .order_by("-purchased_on", "-id")
        )
        for batch in batches:
            total += batch.line_total
            rows.append(
                {
                    "url": reverse("kayd_store:stock_batch_edit", args=[batch.pk]),
                    "title": batch.supplier.name,
                    "when": batch.purchased_on,
                    "meta": "Stock purchase",
                    "amount": batch.line_total,
                    "lines": [
                        {
                            "name": batch.product.name,
                            "detail": f"{trim(batch.quantity)} {batch.product.package_unit} · ${trim(batch.cost)} each",
                            "amount": batch.line_total,
                        }
                    ],
                }
            )
        rows.sort(key=lambda row: (row["when"], row["title"]), reverse=True)
        context["rows"] = rows
        context["total"] = money(total)
    elif kind == "expenses":
        expenses = (
            Expense.objects.filter(expense_date__gte=start, expense_date__lte=end)
            .select_related("account")
            .order_by("-expense_date", "-id")
        )
        context["rows"] = [
            {
                "url": reverse("kayd_store:expense_edit", args=[expense.pk]),
                "title": expense.description,
                "when": expense.expense_date,
                "meta": expense.account.name,
                "amount": expense.amount,
                "lines": [],
            }
            for expense in expenses
        ]
        context["total"] = money(sum((row["amount"] for row in context["rows"]), Decimal("0")))
    elif kind == "supplier":
        payments = (
            Payment.objects.filter(payment_date__gte=start, payment_date__lte=end)
            .select_related("account", "supplier", "purchase", "stock_batch")
            .order_by("-payment_date", "-id")
        )
        rows = []
        for payment in payments:
            if payment.purchase_id:
                url = reverse("kayd_store:purchase_detail", args=[payment.purchase_id])
                meta = f"{payment.account.name} · purchase"
            elif payment.stock_batch_id:
                url = reverse("kayd_store:stock_batch_edit", args=[payment.stock_batch_id])
                meta = f"{payment.account.name} · stock purchase"
            else:
                url = reverse("kayd_store:supplier_account", args=[payment.supplier_id])
                meta = payment.account.name
            if payment.notes:
                meta = f"{meta} · {payment.notes}"
            rows.append(
                {
                    "url": url,
                    "title": payment.supplier.name,
                    "when": payment.payment_date,
                    "meta": meta,
                    "amount": payment.amount,
                    "lines": [],
                }
            )
        context["rows"] = rows
        context["total"] = money(sum((row["amount"] for row in rows), Decimal("0")))
    elif kind == "customer":
        payments = (
            CustomerPayment.objects.filter(payment_date__gte=start, payment_date__lte=end)
            .select_related("account", "customer")
            .order_by("-payment_date", "-id")
        )
        context["rows"] = [
            {
                "url": reverse("kayd_store:customer_detail", args=[payment.customer_id]),
                "title": payment.customer.name,
                "when": payment.payment_date,
                "meta": payment.account.name,
                "amount": payment.amount,
                "lines": [],
            }
            for payment in payments
        ]
        context["total"] = money(
            sum((row["amount"] for row in context["rows"]), Decimal("0"))
        )
    elif kind == "deposits":
        people = []
        held = Decimal("0")
        shillings_held = Decimal("0")
        deposited_total = Decimal("0")
        customers = (
            Customer.objects.filter(daily_entries__kind=CustomerDailyEntry.DEPOSIT)
            .distinct()
            .order_by("name")
        )
        for customer in customers:
            pots = deposit_pots(customer)
            rows = []
            for pot in pots:
                deposit = pot["deposit"]
                rate = (
                    f"$1 = {shillings_text(deposit.exchange_rate)} SLSh"
                    if deposit.exchange_rate
                    else "No rate"
                )
                account_name = deposit.account.name if deposit.account_id else "No account"
                rows.append(
                    {
                        "when": deposit.entry_date,
                        "meta": f"Put in · {account_name} · {rate}",
                        "amount": deposit.amount,
                        "left": f"${pot['dollars_left']} left · {shillings_text(pot['shillings_left'])} SLSh left",
                    }
                )
            for take in customer.daily_entries.filter(
                kind=CustomerDailyEntry.TAKE
            ).select_related("account"):
                account_name = take.account.name if take.account_id else "No account"
                rows.append(
                    {
                        "when": take.entry_date,
                        "meta": f"Taken · {account_name} · {shillings_text(take.shillings)} SLSh",
                        "amount": take.amount,
                        "left": "",
                    }
                )
            for sale in customer.sales.prefetch_related("items__product").order_by("-sale_date", "-id"):
                goods = ", ".join(item.product.name for item in sale.items.all())
                bought = f"Bought · {goods}" if goods else "Bought"
                rows.append(
                    {
                        "when": sale.sale_date,
                        "meta": f"{bought} · {sale.payment_label}",
                        "amount": sale.total,
                        "left": f"Paid ${sale.amount_paid} · still owed ${sale.due}",
                    }
                )
            rows.sort(key=lambda row: row["when"], reverse=True)
            left = money(sum((pot["dollars_left"] for pot in pots), Decimal("0")))
            sh_left = money(sum((pot["shillings_left"] for pot in pots), Decimal("0")))
            deposited = customer.pill_deposited()
            held += left
            shillings_held += sh_left
            deposited_total += deposited
            people.append(
                {
                    "url": reverse("kayd_store:customer_detail", args=[customer.pk]),
                    "name": customer.name,
                    "deposited": deposited,
                    "taken": customer.pill_taken(),
                    "left": left,
                    "bought": money(customer.sales.aggregate(total=Sum("total"))["total"]),
                    "shillings_left": shillings_text(sh_left),
                    "rows": rows,
                }
            )
        context["people"] = people
        context["total"] = money(held)
        context["summaries"] = [
            {"label": "Dollars still held", "amount": money(held)},
            {"label": "Shillings still held", "text": f"{shillings_text(shillings_held)} SLSh"},
            {"label": "Dollars put in", "amount": money(deposited_total)},
        ]
    elif kind == "deposit_bills":
        deposits = (
            CustomerDailyEntry.objects.filter(kind=CustomerDailyEntry.DEPOSIT)
            .select_related("account", "customer")
            .order_by("-entry_date", "-id")
        )
        rows = []
        bill_money = Decimal("0")
        bill_shillings = Decimal("0")
        for deposit in deposits:
            bill_money += deposit.amount
            bill_shillings += deposit.shillings or 0
            rate = (
                f"$1 = {shillings_text(deposit.exchange_rate)} SLSh"
                if deposit.exchange_rate
                else "No rate on this deposit"
            )
            account_name = deposit.account.name if deposit.account_id else "No account"
            rows.append(
                {
                    "url": reverse("kayd_store:customer_detail", args=[deposit.customer_id]),
                    "title": deposit.customer.name,
                    "when": deposit.entry_date,
                    "meta": (
                        f"Deposit bill #{deposit.pk} · {account_name} · {rate}"
                        f" · {shillings_text(deposit.shillings)} SLSh"
                    ),
                    "amount": deposit.amount,
                    "note": deposit.notes,
                    "lines": [
                        {
                            "name": "Bill money",
                            "detail": "Dollars this customer deposited",
                            "amount": deposit.amount,
                        }
                    ],
                }
            )
        context["rows"] = rows
        context["total"] = money(bill_money)
        context["summaries"] = [
            {"label": "Bill money", "amount": money(bill_money)},
            {"label": "Shillings on the bills", "text": f"{shillings_text(bill_shillings)} SLSh"},
            {"label": "Deposit bills", "text": str(len(rows))},
        ]
    elif kind == "daily_cash":
        takes = (
            CustomerDailyEntry.objects.filter(
                kind=CustomerDailyEntry.TAKE,
                entry_date__gte=start,
                entry_date__lte=end,
            )
            .select_related("account", "customer", "customer__daily_plan")
            .order_by("-entry_date", "-id")
        )
        rows = []
        total = Decimal("0")
        shillings = Decimal("0")
        for take in takes:
            total += take.amount
            shillings += take.shillings or 0
            plan = getattr(take.customer, "daily_plan", None)
            if plan and plan.daily_shillings:
                each_day = f"Each day {shillings_text(plan.daily_shillings)} SLSh"
            elif plan:
                each_day = f"Each day ${plan.daily_amount}"
            else:
                each_day = "Each day not set"
            account_name = take.account.name if take.account_id else "No account"
            rows.append(
                {
                    "url": reverse("kayd_store:customer_detail", args=[take.customer_id]),
                    "title": take.customer.name,
                    "when": take.entry_date,
                    "meta": (
                        f"Daily cash bill · {account_name} · {each_day}"
                        f" · {shillings_text(take.shillings)} SLSh"
                    ),
                    "amount": take.amount,
                    "paid": None,
                    "note": take.notes,
                    "lines": [
                        {
                            "name": "Given this day",
                            "detail": each_day,
                            "amount": take.amount,
                        }
                    ],
                }
            )
        total = money(total)
        context["groups"] = [{"title": "Daily cash bill", "rows": rows, "total": total}]
        context["summaries"] = [
            {"label": "Given this period", "amount": total},
            {"label": "Shillings", "text": f"{shillings_text(shillings)} SLSh"},
        ]
        context["total"] = total
    elif kind in {"deposit", "withdraw"}:
        wanted = CustomerDailyEntry.DEPOSIT if kind == "deposit" else CustomerDailyEntry.TAKE
        moves = (
            CustomerDailyEntry.objects.filter(
                kind=wanted,
                entry_date__gte=start,
                entry_date__lte=end,
            )
            .select_related("account", "customer")
            .order_by("-entry_date", "-id")
        )
        rows = []
        total = Decimal("0")
        shillings = Decimal("0")
        for move in moves:
            total += move.amount
            shillings += move.shillings or 0
            account_name = move.account.name if move.account_id else "No account"
            rate = (
                f"$1 = {shillings_text(move.exchange_rate)} SLSh · "
                if move.exchange_rate
                else ""
            )
            label = "Deposited" if kind == "deposit" else "Withdrawn"
            rows.append(
                {
                    "url": reverse("kayd_store:customer_detail", args=[move.customer_id]),
                    "title": move.customer.name,
                    "when": move.entry_date,
                    "meta": f"{label} · {account_name} · {rate}{shillings_text(move.shillings)} SLSh",
                    "amount": move.amount,
                    "paid": None,
                    "note": move.notes,
                    "lines": [],
                }
            )
        total = money(total)
        context["groups"] = [{"title": titles[kind], "rows": rows, "total": total}]
        context["summaries"] = [
            {"label": titles[kind], "amount": total},
            {"label": "Shillings", "text": f"{shillings_text(shillings)} SLSh"},
        ]
        context["total"] = total
    elif kind in {"bills", "bill_out", "bill_in"}:
        out_rows = []
        out_total = Decimal("0")
        for sale in sales:
            out_total += sale.total
            note_bits = []
            if sale.delivered_by:
                note_bits.append(f"Delivered by {sale.delivered_by}")
            if sale.notes:
                note_bits.append(sale.notes)
            out_rows.append(
                {
                    "url": reverse("kayd_store:pos_detail", args=[sale.pk]),
                    "title": sale.customer.name if sale.customer_id else "Walk-in",
                    "when": sale.sale_date,
                    "meta": f"Bill #{sale.pk} · {sale.payment_label}",
                    "amount": sale.total,
                    "paid": sale.amount_paid,
                    "due": sale.due,
                    "discount": sale.discount,
                    "note": " · ".join(note_bits),
                    "lines": [
                        {
                            "name": item.product.name,
                            "detail": f"{item.sold_label()} · ${trim(item.unit_price)} each",
                            "amount": item.line_total,
                        }
                        for item in sale.items.all()
                    ],
                }
            )
        in_rows = []
        in_total = Decimal("0")
        purchases = (
            Purchase.objects.filter(purchase_date__gte=start, purchase_date__lte=end)
            .select_related("supplier")
            .prefetch_related("items__product")
            .order_by("-purchase_date", "-id")
        )
        for purchase in purchases:
            in_total += purchase.total
            in_rows.append(
                {
                    "url": reverse("kayd_store:purchase_detail", args=[purchase.pk]),
                    "title": purchase.supplier.name if purchase.supplier_id else "No supplier",
                    "when": purchase.purchase_date,
                    "meta": f"Bill #{purchase.pk} · {purchase.get_status_display()}",
                    "amount": purchase.total,
                    "paid": purchase.amount_paid,
                    "due": money(purchase.total - purchase.amount_paid),
                    "discount": Decimal("0"),
                    "note": purchase.notes,
                    "lines": [
                        {
                            "name": item.product.name,
                            "detail": (
                                f"{trim(item.quantity)} {item.unit} · ${trim(item.unit_cost)} each"
                                f" · received {trim(item.received_quantity)}"
                            ),
                            "amount": item.line_total,
                        }
                        for item in purchase.items.all()
                    ],
                }
            )
        batches = (
            StockBatch.objects.filter(purchase__isnull=True, purchased_on__gte=start, purchased_on__lte=end)
            .select_related("product", "supplier")
            .order_by("-purchased_on", "-id")
        )
        for batch in batches:
            in_total += batch.line_total
            in_rows.append(
                {
                    "url": reverse("kayd_store:stock_batch_edit", args=[batch.pk]),
                    "title": batch.supplier.name if batch.supplier_id else batch.product.name,
                    "when": batch.purchased_on,
                    "meta": "Stock purchase",
                    "amount": batch.line_total,
                    "paid": None,
                    "due": None,
                    "discount": Decimal("0"),
                    "note": "",
                    "lines": [
                        {
                            "name": batch.product.name,
                            "detail": f"{trim(batch.quantity)} {batch.product.package_unit} · ${trim(batch.cost)} each",
                            "amount": batch.line_total,
                        }
                    ],
                }
            )
        in_rows.sort(key=lambda row: (row["when"], row["title"]), reverse=True)
        out_total = money(out_total)
        in_total = money(in_total)
        groups = []
        summaries = []
        if kind in {"bills", "bill_out"}:
            groups.append({"title": "Bills out", "rows": out_rows, "total": out_total})
            summaries.append({"label": "Bills out", "amount": out_total})
        if kind in {"bills", "bill_in"}:
            groups.append({"title": "Bills in", "rows": in_rows, "total": in_total})
            summaries.append({"label": "Bills in", "amount": in_total})
        context["groups"] = groups
        context["summaries"] = summaries
        context["total"] = money(
            (out_total if kind != "bill_in" else 0) + (in_total if kind != "bill_out" else 0)
        )
    else:
        customer_payments = (
            CustomerPayment.objects.filter(payment_date__gte=start, payment_date__lte=end)
            .select_related("account", "customer")
            .order_by("-payment_date", "-id")
        )
        expenses = (
            Expense.objects.filter(expense_date__gte=start, expense_date__lte=end)
            .select_related("account")
            .order_by("-expense_date", "-id")
        )
        supplier_payments = (
            Payment.objects.filter(payment_date__gte=start, payment_date__lte=end)
            .select_related("account", "supplier")
            .order_by("-payment_date", "-id")
        )
        money_in = []
        for sale in sales:
            if sale.amount_paid <= 0:
                continue
            money_in.append(
                {
                    "url": reverse("kayd_store:pos_detail", args=[sale.pk]),
                    "title": sale.customer.name if sale.customer_id else "Walk-in",
                    "when": sale.sale_date,
                    "meta": f"Sale paid · {sale.payment_label}",
                    "amount": sale.amount_paid,
                }
            )
        for row in customer_payments:
            money_in.append(
                {
                    "url": reverse("kayd_store:customer_detail", args=[row.customer_id]),
                    "title": row.customer.name,
                    "when": row.payment_date,
                    "meta": f"Customer payment · {row.account.name}",
                    "amount": row.amount,
                }
            )
        pill_deposits = (
            CustomerDailyEntry.objects.filter(
                kind=CustomerDailyEntry.DEPOSIT,
                entry_date__gte=start,
                entry_date__lte=end,
            )
            .select_related("account", "customer")
            .order_by("-entry_date", "-id")
        )
        pill_takes = (
            CustomerDailyEntry.objects.filter(
                kind=CustomerDailyEntry.TAKE,
                entry_date__gte=start,
                entry_date__lte=end,
            )
            .select_related("account", "customer")
            .order_by("-entry_date", "-id")
        )
        for row in pill_deposits:
            money_in.append(
                {
                    "url": reverse("kayd_store:customer_detail", args=[row.customer_id]),
                    "title": row.customer.name,
                    "when": row.entry_date,
                    "meta": f"Pill deposit · {row.account.name}",
                    "amount": row.amount,
                }
            )
        money_out = []
        for row in expenses:
            money_out.append(
                {
                    "url": reverse("kayd_store:expense_edit", args=[row.pk]),
                    "title": row.description,
                    "when": row.expense_date,
                    "meta": f"Expense · {row.account.name}",
                    "amount": row.amount,
                }
            )
        for row in supplier_payments:
            money_out.append(
                {
                    "url": reverse("kayd_store:supplier_account", args=[row.supplier_id]),
                    "title": row.supplier.name,
                    "when": row.payment_date,
                    "meta": f"Supplier paid · {row.account.name}",
                    "amount": row.amount,
                }
            )
        for row in pill_takes:
            money_out.append(
                {
                    "url": reverse("kayd_store:customer_detail", args=[row.customer_id]),
                    "title": row.customer.name,
                    "when": row.entry_date,
                    "meta": f"Pill take · {row.account.name}",
                    "amount": row.amount,
                }
            )
        loans = (
            CustomerLoan.objects.filter(loan_date__gte=start, loan_date__lte=end)
            .select_related("account", "customer")
            .order_by("-loan_date", "-id")
        )
        for row in loans:
            money_out.append(
                {
                    "url": reverse("kayd_store:customer_detail", args=[row.customer_id]),
                    "title": row.customer.name,
                    "when": row.loan_date,
                    "meta": f"Borrowed · {row.account.name}",
                    "amount": row.amount,
                }
            )
        inn = money(sum((row["amount"] for row in money_in), Decimal("0")))
        out = money(sum((row["amount"] for row in money_out), Decimal("0")))
        context["groups"] = [
            {"title": "Money in", "rows": money_in, "total": inn},
            {"title": "Money out", "rows": money_out, "total": out},
        ]
        context["total"] = money(inn - out)
    return render(request, "kayd_store/report_section.html", context)


def product_list(request):
    query = request.GET.get("q", "").strip()
    products = Product.objects.select_related("category", "subcategory").prefetch_related(
        "sale_units", "stock_sizes", "batches"
    )
    if query:
        products = products.filter(_starts_with_q("name", query=query))
    return render(
        request,
        "kayd_store/product_list.html",
        {"products": _with_lots(products), "query": query},
    )


def _validation_text(error):
    if getattr(error, "message_dict", None):
        parts = []
        for items in error.message_dict.values():
            parts.extend(items)
        return " ".join(parts)
    return " ".join(error.messages)


def _save_quick_catalog(request):
    data = request.POST.copy()
    kind = data.get("create")
    if kind == "category":
        name = (data.get("new_category") or "").strip()
        if not name:
            messages.error(request, "Category name is required.")
            return data, False
        try:
            category = Category(name=name)
            category.save()
        except ValidationError as error:
            messages.error(request, _validation_text(error))
            existing = Category.objects.filter(name__iexact=name).first()
            if existing:
                data["category"] = str(existing.pk)
            return data, False
        data["category"] = str(category.pk)
        messages.success(request, "Category saved.")
        return data, True
    name = (data.get("new_subcategory") or "").strip()
    category_id = data.get("category")
    if not name:
        messages.error(request, "Subcategory name is required.")
        return data, False
    if not str(category_id).isdigit() or not Category.objects.filter(pk=category_id).exists():
        messages.error(request, "Choose a category first, or create one.")
        return data, False
    try:
        subcategory = Subcategory(category_id=category_id, name=name)
        subcategory.save()
    except ValidationError as error:
        messages.error(request, _validation_text(error))
        existing = Subcategory.objects.filter(
            category_id=category_id, name__iexact=name
        ).first()
        if existing:
            data["subcategory"] = str(existing.pk)
        return data, False
    data["subcategory"] = str(subcategory.pk)
    messages.success(request, "Subcategory saved.")
    return data, True


def _posted_cartons(post, index):
    rows = []
    for number in range(30):
        pieces_key = f"stock_sizes-{index}-carton-{number}-pieces"
        price_key = f"stock_sizes-{index}-carton-{number}-price"
        buy_key = f"stock_sizes-{index}-carton-{number}-buy"
        if pieces_key not in post and price_key not in post and buy_key not in post:
            continue
        pieces = (post.get(pieces_key) or "").strip()
        price = (post.get(price_key) or "").strip()
        buy = (post.get(buy_key) or "").strip()
        if pieces or price or buy:
            rows.append((pieces, price, buy))
    if rows:
        return rows
    pieces = (post.get(f"stock_sizes-{index}-pieces_per_carton") or "").strip()
    price = (post.get(f"stock_sizes-{index}-carton_price") or "").strip()
    if pieces.isdigit() and int(pieces) > 1:
        return [(pieces, price or "0", "0")]
    if price not in {"", "0", "0.00"}:
        return [(pieces or "0", price, "0")]
    return []


def _parse_size_cartons(request, size_formset):
    errors = []
    plan = {}
    for index, size_form in enumerate(size_formset.forms):
        cleaned = getattr(size_form, "cleaned_data", None) or {}
        label = (cleaned.get("label") or "").strip()
        if not label or cleaned.get("DELETE"):
            continue
        parsed = []
        seen = set()
        for pieces_raw, price_raw, buy_raw in _posted_cartons(request.POST, index):
            try:
                pieces = int(pieces_raw)
            except (TypeError, ValueError):
                errors.append(f"{label}: carton pieces must be a whole number.")
                continue
            if pieces < 2:
                errors.append(f"{label}: a carton holds at least 2 pieces.")
                continue
            if pieces in seen:
                errors.append(f"{label}: carton of {pieces} is written twice.")
                continue
            seen.add(pieces)
            try:
                price = money(Decimal(price_raw or "0"))
            except (InvalidOperation, TypeError):
                errors.append(f"{label}: carton price must be a number.")
                continue
            if price < 0:
                errors.append(f"{label}: carton price cannot be negative.")
                continue
            try:
                buy_cost = money(Decimal(buy_raw or "0"))
            except (InvalidOperation, TypeError):
                errors.append(f"{label}: carton buy cost must be a number.")
                continue
            if buy_cost < 0:
                errors.append(f"{label}: carton buy cost cannot be negative.")
                continue
            parsed.append((pieces, price, buy_cost))
        plan[index] = parsed
    return errors, plan


def _store_size_cartons(size_formset, plan):
    for index, size_form in enumerate(size_formset.forms):
        if index not in plan or not size_form.instance.pk:
            continue
        if (getattr(size_form, "cleaned_data", None) or {}).get("DELETE"):
            continue
        size = size_form.instance
        size.cartons.all().delete()
        for pieces, price, buy_cost in plan[index]:
            SizeCarton.objects.create(
                stock_size=size, pieces=pieces, price=price, buy_cost=buy_cost
            )
        if plan[index]:
            pieces, price, _buy_cost = min(plan[index], key=lambda row: row[0])
        else:
            pieces, price = 1, money(0)
        ProductStockSize.objects.filter(pk=size.pk).update(
            pieces_per_carton=pieces,
            carton_price=price,
        )


def _ensure_default_sale_unit(product):
    """POS needs at least one sell size — default to 1 stock unit."""
    if product.sale_units.exists():
        return
    ProductSaleUnit.objects.create(product=product, quantity=Decimal("1"))


def _product_form(request, title, product=None):
    quick = request.method == "POST" and request.POST.get("create") in {
        "category",
        "subcategory",
    }
    posted = request.POST or None
    open_create = ""
    if quick:
        posted, saved = _save_quick_catalog(request)
        if not saved:
            open_create = request.POST.get("create")
    form = ProductForm(posted, instance=product)
    formset = ProductSaleUnitFormSet(
        posted,
        instance=product or Product(),
        prefix="sale_units",
    )
    size_posted = posted if posted is not None and "stock_sizes-TOTAL_FORMS" in posted else None
    size_formset = ProductStockSizeFormSet(
        size_posted,
        instance=product or Product(),
        prefix="stock_sizes",
    )
    if request.method == "POST" and not quick:
        form_valid = form.is_valid()
        formset_valid = formset.is_valid()
        sizes_valid = size_posted is None or size_formset.is_valid()
        carton_errors, carton_plan = ([], {})
        if sizes_valid and size_posted is not None:
            carton_errors, carton_plan = _parse_size_cartons(request, size_formset)
            for text in carton_errors:
                messages.error(request, text)
        if form_valid and formset_valid and sizes_valid and not carton_errors:
            saved = form.save()
            formset.instance = saved
            formset.save()
            if size_posted is not None:
                size_formset.instance = saved
                size_formset.save()
                _store_size_cartons(size_formset, carton_plan)
            _ensure_default_sale_unit(saved)
            messages.success(request, "Product saved.")
            return redirect("kayd_store:product_list")
    return render(
        request,
        "kayd_store/product_form.html",
        {
            "form": form,
            "formset": formset,
            "size_formset": size_formset,
            "title": title,
            "open_create": open_create,
            "show_errors": request.method == "POST" and not quick,
        },
    )


def product_create(request):
    return _product_form(request, "Add product / Ku dar alaab")


def product_edit(request, pk):
    product = get_object_or_404(Product, pk=pk)
    return _product_form(request, "Edit product / Wax ka beddel alaabta", product)


@require_POST
def product_delete(request, pk):
    product = get_object_or_404(Product, pk=pk)
    try:
        product.delete()
    except ProtectedError:
        messages.error(request, "This product is used in shop records, so it stays.")
    else:
        messages.success(request, "Product deleted.")
    return redirect("kayd_store:product_list")


def _purchase_catalog():
    rows = []
    for product in Product.objects.order_by("name"):
        rows.append(
            {
                "id": product.pk,
                "stock_unit": product.stock_unit,
                "package_unit": product.package_unit,
            }
        )
    return rows


def _purchase_form(request, title, purchase=None):
    if not Product.objects.exists() or not Supplier.objects.exists():
        return render(
            request,
            "kayd_store/purchase_form.html",
            {
                "title": title,
                "needs_setup": True,
                "needs_supplier": not Supplier.objects.exists(),
                "needs_product": not Product.objects.exists(),
            },
        )
    ensure_shop_accounts()
    initial = {}
    if purchase is None:
        supplier_id = request.GET.get("supplier", "")
        if supplier_id.isdigit() and Supplier.objects.filter(pk=supplier_id).exists():
            initial["supplier"] = supplier_id
    form = PurchaseForm(request.POST or None, instance=purchase, initial=initial)
    formset = PurchaseItemFormSet(
        request.POST or None,
        instance=purchase or Purchase(),
        prefix="items",
    )
    accounts = _shop_accounts()
    pay_error = ""
    if request.method == "POST":
        form_valid = form.is_valid()
        formset_valid = formset.is_valid()
        amount_paid_now = money(0)
        pay_account = None
        raw_pay = (request.POST.get("amount_paid_now") or "").strip()
        if raw_pay:
            try:
                amount_paid_now = money(Decimal(raw_pay))
            except (InvalidOperation, TypeError):
                pay_error = "Enter a valid amount paid now."
                form_valid = False
            if amount_paid_now < 0:
                pay_error = "Paid now cannot be negative."
                form_valid = False
        if amount_paid_now > 0:
            account_id = request.POST.get("pay_account", "")
            pay_account = Account.objects.filter(
                pk=account_id, name__in=SHOP_ACCOUNTS
            ).first()
            if pay_account is None:
                pay_error = "Choose Saad, eDahab, or Cash for the amount paid now."
                form_valid = False
        if form_valid and formset_valid and not pay_error:
            with transaction.atomic():
                saved = form.save(commit=False)
                if saved.status == Purchase.ORDERED or not saved.pk:
                    saved.status = Purchase.ORDERED
                saved.total = money(0)
                saved.save()
                formset.instance = saved
                formset.save()
                total = money(saved.items.aggregate(total=Sum("line_total"))["total"])
                saved.total = total
                saved.save(update_fields=["total", "updated_at"])
                if amount_paid_now > total and total > 0:
                    pay_error = "Paid now cannot be more than the purchase total."
                    transaction.set_rollback(True)
                    saved = None
                elif amount_paid_now > 0 and pay_account is not None:
                    if purchase is not None:
                        Payment.objects.filter(purchase=saved).delete()
                    Payment.objects.create(
                        account=pay_account,
                        supplier=saved.supplier,
                        purchase=saved,
                        amount=amount_paid_now,
                        notes="Paid when ordering",
                    )
            if saved is not None and not pay_error:
                messages.success(request, "Purchase saved.")
                return redirect("kayd_store:purchase_detail", pk=saved.pk)
        if pay_error:
            messages.error(request, pay_error)
    paid_now_value = ""
    pay_account_value = ""
    if request.method == "POST":
        paid_now_value = request.POST.get("amount_paid_now", "")
        pay_account_value = request.POST.get("pay_account", "")
    elif purchase is not None and purchase.amount_paid > 0:
        paid_now_value = format(purchase.amount_paid, "f")
        last = purchase.payments.order_by("-id").first()
        if last:
            pay_account_value = str(last.account_id)
    return render(
        request,
        "kayd_store/purchase_form.html",
        {
            "form": form,
            "formset": formset,
            "title": title,
            "products_json": _purchase_catalog(),
            "accounts": accounts,
            "amount_paid_now": paid_now_value,
            "pay_account": pay_account_value,
            "needs_setup": False,
            "show_errors": request.method == "POST",
        },
    )


def purchase_list(request):
    purchases = Purchase.objects.select_related("supplier")
    batches = StockBatch.objects.filter(purchase__isnull=True).select_related("product", "supplier")
    return render(
        request,
        "kayd_store/purchase_list.html",
        {"purchases": purchases, "batches": batches},
    )


def stock_batch_create(request):
    ensure_shop_accounts()
    form = StockBatchForm(request.POST or None, request.FILES or None)
    if request.method == "POST" and form.is_valid():
        with transaction.atomic():
            batch = form.save(commit=False)
            batch.quantity_left = batch.content_units()
            batch.save()
            Product.objects.filter(pk=batch.product_id).update(
                stock_on_hand=F("stock_on_hand") + batch.quantity_left,
                buy_cost=batch.cost,
            )
            _add_size_stock(batch.stock_size_id, batch.quantity_left)
            SupplierProduct.objects.get_or_create(
                supplier=batch.supplier, product=batch.product
            )
            paid = money(form.cleaned_data.get("amount_paid") or 0)
            if paid > 0:
                Payment.objects.create(
                    account=form.cleaned_data["pay_account"],
                    supplier=batch.supplier,
                    stock_batch=batch,
                    amount=paid,
                    payment_date=batch.purchased_on,
                    notes="Paid when purchasing stock",
                )
            _save_posted_sell_prices(request, batch.product)
        messages.success(request, "Stock purchase saved as its own batch.")
        return redirect("kayd_store:purchase_list")
    return render(
        request,
        "kayd_store/stock_batch_form.html",
        {
            "form": form,
            "title": "Stock purchase",
            "sell_catalog": _sell_price_catalog(),
            "show_errors": request.method == "POST",
        },
    )


def stock_batch_edit(request, pk):
    batch = get_object_or_404(StockBatch.objects.select_related("product", "supplier"), pk=pk)
    old_quantity = batch.quantity
    form = StockBatchForm(request.POST or None, request.FILES or None, instance=batch)
    if request.method == "POST" and form.is_valid():
        with transaction.atomic():
            updated = form.save(commit=False)
            old_content = (
                Decimal(old_quantity) * Decimal(updated.product.package_content)
            ).quantize(Decimal("0.001"))
            new_content = updated.content_units()
            sold = old_content - Decimal(batch.quantity_left)
            if new_content < sold:
                form.add_error(
                    "quantity",
                    "Quantity cannot be less than what was already sold from this batch.",
                )
            else:
                updated.quantity_left = (new_content - sold).quantize(Decimal("0.001"))
                old_size_id = batch.stock_size_id
                new_size_id = updated.stock_size_id
                size_delta = new_content - old_content
                if old_size_id == new_size_id:
                    if _size_would_go_negative(new_size_id, size_delta):
                        form.add_error(
                            "quantity",
                            "That size does not have enough stock for this change.",
                        )
                    else:
                        updated.save()
                        Product.objects.filter(pk=updated.product_id).update(
                            stock_on_hand=F("stock_on_hand") + size_delta
                        )
                        _add_size_stock(new_size_id, size_delta)
                        _save_posted_sell_prices(request, updated.product)
                        messages.success(request, "Stock purchase updated.")
                        return redirect("kayd_store:purchase_list")
                elif _size_would_go_negative(old_size_id, -old_content):
                    form.add_error(
                        "stock_size",
                        "That size does not have enough stock for this change.",
                    )
                else:
                    updated.save()
                    Product.objects.filter(pk=updated.product_id).update(
                        stock_on_hand=F("stock_on_hand") + size_delta
                    )
                    _add_size_stock(old_size_id, -old_content)
                    _add_size_stock(new_size_id, new_content)
                    _save_posted_sell_prices(request, updated.product)
                    messages.success(request, "Stock purchase updated.")
                    return redirect("kayd_store:purchase_list")
    return render(
        request,
        "kayd_store/stock_batch_form.html",
        {
            "form": form,
            "title": "Edit stock purchase",
            "sell_catalog": _sell_price_catalog(),
            "show_errors": request.method == "POST",
        },
    )


def _add_size_stock(size_id, delta):
    if not size_id or not delta:
        return
    ProductStockSize.objects.filter(pk=size_id).update(
        stock_on_hand=F("stock_on_hand") + Decimal(delta)
    )


def _size_would_go_negative(size_id, delta):
    if not size_id or not delta:
        return False
    size = ProductStockSize.objects.filter(pk=size_id).first()
    if size is None:
        return False
    return Decimal(size.stock_on_hand) + Decimal(delta) < 0


def _sell_price_catalog():
    rows = []
    for product in Product.objects.prefetch_related("sale_units", "stock_sizes").order_by("name"):
        rows.append(
            {
                "id": product.pk,
                "units": [
                    {
                        "id": unit.pk,
                        "label": f"{trim(unit.quantity)} {product.stock_unit}",
                        "price": trim(unit.selling_price),
                    }
                    for unit in product.sale_units.all()
                ],
                "sizes": [
                    {"id": size.pk, "label": size.label}
                    for size in product.stock_sizes.all()
                ],
            }
        )
    return rows


def _save_posted_sell_prices(request, product):
    for unit in product.sale_units.all():
        raw = (request.POST.get(f"sell-price-{unit.pk}") or "").strip()
        if raw == "":
            continue
        try:
            unit.selling_price = money(Decimal(raw))
        except (InvalidOperation, TypeError):
            continue
        if unit.selling_price < 0:
            continue
        unit.save(update_fields=["selling_price"])


def alerts(request):
    today = date.today()
    low = [product for product in Product.objects.order_by("name") if product.is_low_stock()]
    expiring = []
    for batch in StockBatch.objects.select_related("product", "stock_size", "supplier").filter(
        expiry_date__isnull=False, quantity_left__gt=0
    ):
        if batch.expiry_alert():
            expiring.append(batch)
    expiring.sort(key=lambda batch: batch.expiry_date or today)
    return render(
        request,
        "kayd_store/alerts.html",
        {
            "low_stock": low,
            "expiring": expiring,
            "reminders": due_reminders(),
            "today": today,
        },
    )


def purchase_create(request):
    return _purchase_form(request, "Add purchase")


def purchase_detail(request, pk):
    purchase = get_object_or_404(
        Purchase.objects.select_related("supplier").prefetch_related(
            "items__product__sale_units",
            "items__product__stock_sizes",
            "items__stock_size",
        ),
        pk=pk,
    )
    return render(
        request,
        "kayd_store/purchase_detail.html",
        {
            "purchase": purchase,
            "accounts": Account.objects.filter(name__in=SHOP_ACCOUNTS).order_by(
                Case(*[When(name=name, then=index) for index, name in enumerate(SHOP_ACCOUNTS)])
            ),
        },
    )


def purchase_edit(request, pk):
    purchase = get_object_or_404(Purchase, pk=pk)
    if purchase.items.filter(received_quantity__gt=0).exists():
        messages.error(request, "Received goods stay on the purchase.")
        return redirect("kayd_store:purchase_detail", pk=purchase.pk)
    return _purchase_form(request, "Edit purchase", purchase)


def _parse_sell_sizes(raw, fallback=None):
    sizes = []
    seen = set()
    for part in (raw or "").replace(";", ",").replace(" ", ",").split(","):
        part = part.strip()
        if not part:
            continue
        try:
            value = Decimal(part)
        except InvalidOperation:
            raise ValidationError(f"Sell size “{part}” is not a number.")
        if value <= 0:
            raise ValidationError("Sell sizes must be greater than zero.")
        key = format(value.normalize(), "f")
        if key in seen:
            continue
        seen.add(key)
        sizes.append(value)
    if not sizes and fallback is not None:
        sizes = [Decimal(fallback)]
    if not sizes:
        raise ValidationError("Add at least one POS sell size.")
    return sizes


def _apply_product_edit_on_receive(request, item):
    """Update product package/size/sell sizes from the receive form, then sync the line."""
    product = item.product
    prefix = f"prod-{item.pk}-"
    package_unit = (request.POST.get(f"{prefix}package_unit") or product.package_unit).strip()
    stock_unit = (request.POST.get(f"{prefix}stock_unit") or product.stock_unit).strip()
    content_raw = (request.POST.get(f"{prefix}package_content") or "").strip()
    fill_amount_raw = (request.POST.get(f"{prefix}fill_amount") or "").strip()
    fill_unit = (request.POST.get(f"{prefix}fill_unit") or "").strip()
    sizes_raw = request.POST.get(f"{prefix}sell_sizes")
    if sizes_raw is None:
        sizes_raw = ", ".join(
            format(unit.quantity.normalize(), "f") for unit in product.sale_units.all()
        )

    try:
        package_content = Decimal(
            content_raw if content_raw != "" else product.package_content
        )
    except InvalidOperation as error:
        raise ValidationError("Package content must be a number.") from error
    if package_content <= 0:
        raise ValidationError("Package content must be greater than zero.")

    fill_amount = None
    if fill_amount_raw:
        try:
            fill_amount = Decimal(fill_amount_raw)
        except InvalidOperation as error:
            raise ValidationError("Fill amount must be a number.") from error

    sell_sizes = _parse_sell_sizes(sizes_raw, fallback=package_content)

    old_package = product.package_unit
    old_stock = product.stock_unit
    old_prices = {trim(unit.quantity): unit.selling_price for unit in product.sale_units.all()}

    product.package_unit = package_unit
    product.stock_unit = stock_unit
    product.package_content = package_content
    product.fill_amount = fill_amount
    product.fill_unit = fill_unit
    product.save()

    product.sale_units.all().delete()
    for quantity in sell_sizes:
        key = trim(quantity)
        raw = (request.POST.get(f"size-price-{item.pk}-{key}") or "").strip()
        if raw:
            try:
                price = money(Decimal(raw))
            except (InvalidOperation, TypeError) as error:
                raise ValidationError("Enter each sell-size price as dollars.") from error
            if price < 0:
                raise ValidationError("A sell-size price cannot be negative.")
        else:
            price = old_prices.get(key, money(0))
        ProductSaleUnit.objects.create(
            product=product, quantity=quantity, selling_price=price
        )

    if item.unit == old_package and package_unit != old_package:
        item.unit = package_unit
    elif item.unit == old_stock and stock_unit != old_stock:
        item.unit = stock_unit
    item.stock_unit = product.stock_unit
    item.package_unit = product.package_unit
    item.package_content = product.package_content
    item.save()
    return product


def _purchase_for_accept(pk):
    return get_object_or_404(
        Purchase.objects.select_related("supplier").prefetch_related(
            "items__product__sale_units",
            "items__product__stock_sizes",
            "items__stock_size",
        ),
        pk=pk,
    )


def _accept_redirect(purchase):
    """Stay on the inventory accept page until the order is fully in stock."""
    purchase.refresh_from_db()
    if purchase.status == Purchase.RECEIVED:
        return redirect("kayd_store:inventory_list")
    return redirect("kayd_store:inventory_accept", pk=purchase.pk)


def inventory_accept(request, pk):
    purchase = _purchase_for_accept(pk)
    return render(
        request,
        "kayd_store/inventory_accept.html",
        {"purchase": purchase},
    )


def _save_receive_batch(purchase, item, quantity, unit_cost, added, stock_size, expiry, pack_size=None):
    """One receipt stays its own lot. Cost stays the price of one buy unit."""
    content = Decimal(item.package_content or 1)
    if pack_size:
        content = Decimal(pack_size)
    elif stock_size is not None and stock_size.pieces_per_carton > 1:
        content = Decimal(stock_size.pieces_per_carton)
    if content <= 0:
        content = Decimal("1")
    if item.unit == item.package_unit and item.unit != item.stock_unit:
        batch_quantity = quantity
        batch_cost = unit_cost
    else:
        batch_quantity = (Decimal(added) / content).quantize(Decimal("0.001"))
        if batch_quantity < Decimal("0.001"):
            batch_quantity = Decimal("0.001")
        batch_cost = money(Decimal(unit_cost) * content)
    StockBatch.objects.create(
        product_id=item.product_id,
        stock_size=stock_size,
        supplier_id=purchase.supplier_id,
        purchase=purchase,
        quantity=batch_quantity,
        cost=batch_cost,
        purchased_on=purchase.purchase_date,
        expiry_date=expiry,
        quantity_left=added,
        pack_size=pack_size,
    )


@require_POST
def purchase_receive(request, pk):
    purchase = _purchase_for_accept(pk)
    if not purchase.supplier_id:
        messages.error(request, "Choose a supplier before receiving goods.")
        return redirect("kayd_store:inventory_accept", pk=purchase.pk)

    changes = []
    for item in purchase.items.all():
        raw = (request.POST.get(f"receive-{item.pk}") or "").strip()
        if not raw:
            continue
        try:
            quantity = Decimal(raw)
        except InvalidOperation:
            messages.error(request, "Enter the quantity you received.")
            return redirect("kayd_store:inventory_accept", pk=purchase.pk)
        if quantity <= 0:
            continue
        if item.received_quantity + quantity > item.quantity:
            messages.error(request, "You can only receive what is still on the order.")
            return redirect("kayd_store:inventory_accept", pk=purchase.pk)

        cost_raw = (request.POST.get(f"cost-{item.pk}") or "").strip()
        sell_raw = (request.POST.get(f"sell-{item.pk}") or "").strip()
        update_cost = cost_raw != ""
        update_sell = sell_raw != ""
        try:
            unit_cost = money(Decimal(cost_raw)) if update_cost else money(item.unit_cost)
            sell_price = money(Decimal(sell_raw)) if update_sell else money(item.sell_price)
        except (InvalidOperation, TypeError):
            messages.error(request, "Qiimaha waa inuu tiro ahaadaa.")
            return redirect("kayd_store:inventory_accept", pk=purchase.pk)
        if unit_cost < 0 or sell_price < 0:
            messages.error(request, "Qiimuhu ma noqon karo mid taban.")
            return redirect("kayd_store:inventory_accept", pk=purchase.pk)
        sizes = list(item.product.stock_sizes.all())
        stock_size = None
        raw_size = (request.POST.get(f"stock-size-{item.pk}") or "").strip()
        if raw_size:
            stock_size = next((size for size in sizes if str(size.pk) == raw_size), None)
            if stock_size is None:
                messages.error(request, f"Dooro cabbirka {item.product.name}.")
                return redirect("kayd_store:inventory_accept", pk=purchase.pk)
        raw_expiry = (request.POST.get(f"expiry-{item.pk}") or "").strip()
        expiry = None
        if raw_expiry:
            try:
                expiry = date.fromisoformat(raw_expiry)
            except ValueError:
                messages.error(request, "Expiry date is not a real date. / Taariikhdu sax ma aha.")
                return redirect("kayd_store:inventory_accept", pk=purchase.pk)
            if expiry < purchase.purchase_date:
                messages.error(
                    request,
                    "Expiry cannot be before the purchase date. / Taariikhdu kama horreysan karto maalinta la soo iibsaday.",
                )
                return redirect("kayd_store:inventory_accept", pk=purchase.pk)
        changes.append(
            (item, quantity, unit_cost, sell_price, stock_size, update_cost, update_sell, expiry)
        )

    if not changes:
        messages.error(request, "Enter the quantity you received.")
        return redirect("kayd_store:inventory_accept", pk=purchase.pk)

    pay_amount = money(0)
    raw_pay = (request.POST.get("pay_amount") or "").strip()
    if raw_pay:
        try:
            pay_amount = money(Decimal(raw_pay))
        except (InvalidOperation, TypeError):
            messages.error(request, "Enter a valid payment amount.")
            return redirect("kayd_store:inventory_accept", pk=purchase.pk)
    pay_account = None
    if pay_amount > 0:
        account_id = request.POST.get("account", "")
        pay_account = Account.objects.filter(
            pk=account_id, name__in=SHOP_ACCOUNTS
        ).first()
        if pay_account is None:
            messages.error(request, "Choose Saad, eDahab, or Cash to pay.")
            return redirect("kayd_store:inventory_accept", pk=purchase.pk)

    try:
        with transaction.atomic():
            for item, quantity, unit_cost, sell_price, stock_size, update_cost, update_sell, expiry in changes:
                _apply_product_edit_on_receive(request, item)
                item.refresh_from_db()
                if update_cost:
                    item.unit_cost = unit_cost
                if update_sell:
                    item.sell_price = sell_price
                item.line_total = money(item.quantity * item.unit_cost)
                item.received_quantity += quantity
                item.stock_size = stock_size
                pack_size = None
                if (
                    stock_size is not None
                    and item.unit == item.package_unit
                    and item.unit != item.stock_unit
                ):
                    cartons = list(stock_size.cartons.all())
                    raw_carton = (request.POST.get(f"receive-carton-{item.pk}") or "").strip()
                    chosen = None
                    if raw_carton:
                        chosen = next((row for row in cartons if str(row.pk) == raw_carton), None)
                        if chosen is None:
                            raise ValidationError("Choose a carton of this size.")
                    elif len(cartons) == 1:
                        chosen = cartons[0]
                    elif len(cartons) > 1:
                        options = ", ".join(str(row.pieces) for row in cartons)
                        raise ValidationError(
                            f"Choose the carton of {stock_size.label}: {options} pieces."
                        )
                    elif stock_size.pieces_per_carton > 1:
                        pack_size = stock_size.pieces_per_carton
                    if chosen is not None:
                        item._receive_pieces = chosen.pieces
                        pack_size = chosen.pieces
                item.save()
                added = item.to_stock_units(quantity)
                Product.objects.filter(pk=item.product_id).update(
                    stock_on_hand=F("stock_on_hand") + added
                )
                if stock_size is not None:
                    _add_size_stock(stock_size.pk, added)
                    raw_size_price = (request.POST.get(f"stock-size-price-{item.pk}") or "").strip()
                    if raw_size_price:
                        stock_size.selling_price = money(Decimal(raw_size_price))
                        stock_size.save(update_fields=["selling_price"])
                if update_cost or update_sell:
                    item.apply_prices_to_product(
                        update_cost=update_cost, update_sell=update_sell
                    )
                _save_receive_batch(
                    purchase, item, quantity, unit_cost, added, stock_size, expiry, pack_size
                )
            purchase.refresh_total()
            purchase.refresh_status()
            purchase.refresh_from_db()
            if pay_amount > 0 and pay_account is not None:
                due = purchase.balance
                if pay_amount > due:
                    raise ValidationError("Payment cannot be more than the balance due.")
                Payment.objects.create(
                    account=pay_account,
                    supplier=purchase.supplier,
                    purchase=purchase,
                    amount=pay_amount,
                    notes="Paid when receiving",
                )
    except ValidationError as error:
        messages.error(request, _validation_text(error))
        return redirect("kayd_store:inventory_accept", pk=purchase.pk)

    messages.success(
        request,
        "Stock increased. Sale sizes, cost, and selling price are updated."
        + (" Payment was also saved." if pay_amount > 0 else ""),
    )
    return _accept_redirect(purchase)


@require_POST
def purchase_pay(request, pk):
    purchase = get_object_or_404(
        Purchase.objects.select_related("supplier"),
        pk=pk,
    )
    if not purchase.supplier_id:
        messages.error(request, "Choose a supplier first.")
        return redirect("kayd_store:purchase_detail", pk=purchase.pk)
    due = purchase.balance
    if due <= 0:
        messages.error(request, "This purchase is already paid.")
        return redirect("kayd_store:purchase_detail", pk=purchase.pk)
    raw = (request.POST.get("pay_amount") or "").strip()
    try:
        amount = money(Decimal(raw))
    except (InvalidOperation, TypeError):
        messages.error(request, "Enter the amount to pay.")
        return redirect("kayd_store:purchase_detail", pk=purchase.pk)
    if amount <= 0:
        messages.error(request, "Payment must be greater than zero.")
        return redirect("kayd_store:purchase_detail", pk=purchase.pk)
    if amount > due:
        messages.error(request, "Payment cannot be more than the balance due.")
        return redirect("kayd_store:purchase_detail", pk=purchase.pk)
    account_id = request.POST.get("account", "")
    account = Account.objects.filter(pk=account_id, name__in=SHOP_ACCOUNTS).first()
    if account is None:
        messages.error(request, "Choose Saad, eDahab, or Cash.")
        return redirect("kayd_store:purchase_detail", pk=purchase.pk)
    Payment.objects.create(
        account=account,
        supplier=purchase.supplier,
        purchase=purchase,
        amount=amount,
        notes="Supplier payment",
    )
    messages.success(request, f"Paid ${amount} toward this purchase.")
    return redirect("kayd_store:purchase_detail", pk=purchase.pk)


@require_POST
def purchase_delete(request, pk):
    purchase = get_object_or_404(Purchase, pk=pk)
    if purchase.status != Purchase.ORDERED or purchase.items.filter(received_quantity__gt=0).exists():
        messages.error(request, "This purchase has received goods, so it stays.")
    else:
        purchase.delete()
        messages.success(request, "Purchase deleted.")
    return redirect("kayd_store:purchase_list")


def supplier_list(request):
    return render(
        request,
        "kayd_store/supplier_list.html",
        {"suppliers": Supplier.objects.all()},
    )


def supplier_create(request):
    return _model_form(
        request,
        SupplierForm,
        "Add supplier",
        "kayd_store/form.html",
        "kayd_store:supplier_list",
        "Supplier saved.",
    )


def supplier_edit(request, pk):
    supplier = get_object_or_404(Supplier, pk=pk)
    form = SupplierForm(request.POST or None, instance=supplier)
    if request.method == "POST" and form.is_valid():
        form.save()
        messages.success(request, "Supplier saved.")
        return redirect("kayd_store:supplier_account", pk=supplier.pk)
    return render(
        request,
        "kayd_store/form.html",
        {"form": form, "title": "Edit supplier", "needs_setup": False},
    )


def supplier_account(request, pk):
    supplier = get_object_or_404(Supplier, pk=pk)
    product_form = SupplierProductsForm(supplier=supplier)
    if request.method == "POST" and "save_products" in request.POST:
        product_form = SupplierProductsForm(request.POST, supplier=supplier)
        if product_form.is_valid():
            product_form.save()
            messages.success(request, "Supplier products updated.")
            return redirect("kayd_store:supplier_account", pk=supplier.pk)
    form = SupplierReceiptForm(
        None if "save_products" in request.POST else request.POST or None,
        None if "save_products" in request.POST else request.FILES or None,
        supplier=supplier,
    )
    if request.method == "POST" and "save_products" not in request.POST and form.is_valid():
        form.save()
        messages.success(request, "Receipt uploaded.")
        return redirect("kayd_store:supplier_account", pk=supplier.pk)
    payments = supplier.payments.select_related("account").prefetch_related("receipts")
    purchases = supplier.purchases.prefetch_related("receipts", "items")
    return render(
        request,
        "kayd_store/supplier_account.html",
        {
            "supplier": supplier,
            "receipt_form": form,
            "payments": payments,
            "purchases": purchases,
            "product_form": product_form,
            "ledger": supplier.ledger(),
        },
    )


def _supplier_ledger(supplier):
    """Chronological purchases (debit) and payments (credit) with running balance."""
    events = []
    opening = money(supplier.opening_balance)
    if opening:
        opened = timezone.localtime(supplier.created_at).date() if supplier.created_at else date.today()
        events.append(
            {
                "kind": "opening",
                "date": opened,
                "sort": (date.min, -1, 0),
                "debit": opening,
                "credit": money(0),
            }
        )
    for purchase in supplier.purchases.all():
        events.append(
            {
                "kind": "purchase",
                "date": purchase.purchase_date,
                "sort": (purchase.purchase_date, 0, purchase.pk),
                "purchase": purchase,
                "debit": money(purchase.total),
                "credit": money(0),
            }
        )
    for payment in supplier.payments.select_related("account", "purchase"):
        events.append(
            {
                "kind": "payment",
                "date": payment.payment_date,
                "sort": (payment.payment_date, 1, payment.pk),
                "payment": payment,
                "debit": money(0),
                "credit": money(payment.amount),
            }
        )
    events.sort(key=lambda row: row["sort"])
    running = money(0)
    for event in events:
        running = money(running + event["debit"] - event["credit"])
        event["balance"] = running
    return events


def supplier_statement(request, pk):
    supplier = get_object_or_404(Supplier, pk=pk)
    shop = get_shop_settings()
    return render(
        request,
        "kayd_store/supplier_statement.html",
        {
            "supplier": supplier,
            "ledger": _supplier_ledger(supplier),
            "shop_name": shop.shop_name,
            "shop_phone": shop.shop_phone,
            "currency_code": shop.currency_code,
            "currency_symbol": shop.currency_symbol,
            "today": date.today(),
        },
    )


def purchase_invoice(request, pk):
    purchase = get_object_or_404(
        Purchase.objects.select_related("supplier").prefetch_related("items__product"),
        pk=pk,
    )
    shop = get_shop_settings()
    item_count = purchase.items.count()
    return render(
        request,
        "kayd_store/purchase_invoice.html",
        {
            "purchase": purchase,
            "shop_name": shop.shop_name,
            "shop_phone": shop.shop_phone,
            "currency_code": shop.currency_code,
            "currency_symbol": shop.currency_symbol,
            "blank_rows": range(max(0, 8 - item_count)),
        },
    )


@require_POST
def supplier_delete(request, pk):
    supplier = get_object_or_404(Supplier, pk=pk)
    if supplier.purchases.exists() or supplier.payments.exists():
        messages.error(request, "This supplier has purchases or payments, so it stays.")
    else:
        supplier.delete()
        messages.success(request, "Supplier deleted.")
    return redirect("kayd_store:supplier_list")


def account_list(request):
    ensure_shop_accounts()
    accounts = Account.objects.filter(name__in=SHOP_ACCOUNTS).order_by(
        Case(*[When(name=name, then=index) for index, name in enumerate(SHOP_ACCOUNTS)])
    )
    return render(
        request,
        "kayd_store/account_list.html",
        {"accounts": accounts, "payables": _people_you_owe()},
    )


def account_edit(request, pk):
    account = get_object_or_404(Account, pk=pk, name__in=SHOP_ACCOUNTS)
    form = AccountForm(request.POST or None, instance=account)
    if request.method == "POST" and form.is_valid():
        form.save()
        messages.success(request, "Account saved.")
        return redirect("kayd_store:account_detail", pk=account.pk)
    return render(
        request,
        "kayd_store/form.html",
        {"form": form, "title": "Edit account", "needs_setup": False},
    )


def account_detail(request, pk):
    ensure_shop_accounts()
    account = get_object_or_404(Account, pk=pk, name__in=SHOP_ACCOUNTS)
    return render(request, "kayd_store/account_detail.html", {"account": account})


def _open_purchases():
    return (
        Purchase.objects.exclude(status=Purchase.RECEIVED)
        .select_related("supplier")
        .prefetch_related("items__product")
        .order_by("-purchase_date", "-pk")
    )


def _with_lots(products):
    rows = list(products)
    for product in rows:
        product.lots = stock_lots(product)
    return rows


def inventory_list(request):
    query = request.GET.get("q", "").strip()
    products = Product.objects.select_related("category", "subcategory").prefetch_related(
        "stock_sizes__cartons", "batches"
    )
    if query:
        products = products.filter(_starts_with_q("name", query=query))
    return render(
        request,
        "kayd_store/inventory_list.html",
        {
            "products": _with_lots(products),
            "query": query,
            "incoming": _open_purchases(),
        },
    )


def _size_adjust_forms(product, sizes, post, posted_size):
    rows = []
    for size in sizes:
        prefix = f"s{size.pk}"
        data = post if posted_size == str(size.pk) else None
        rows.append(
            {
                "size": size,
                "form": StockAdjustForm(
                    data,
                    product=product,
                    prefix=prefix,
                    initial={"quantity": trim(size.stock_on_hand)},
                ),
            }
        )
    return rows


def inventory_detail(request, pk):
    product = get_object_or_404(
        Product.objects.select_related("category", "subcategory").prefetch_related(
            "stock_sizes__cartons", "batches"
        ),
        pk=pk,
    )
    product.lots = stock_lots(product)
    sizes = list(product.stock_sizes.all())
    posted_size = (request.POST.get("size") or "").strip() if request.method == "POST" else ""
    form = None
    if sizes:
        if request.method == "POST" and posted_size:
            size = next((item for item in sizes if str(item.pk) == posted_size), None)
            size_form = StockAdjustForm(
                request.POST,
                product=product,
                prefix=f"s{posted_size}",
                initial={"quantity": trim(size.stock_on_hand) if size else "0"},
            )
            if size is None:
                messages.error(request, "Choose one size to adjust.")
            elif size_form.is_valid():
                with transaction.atomic():
                    locked = ProductStockSize.objects.select_for_update().get(
                        pk=size.pk, product=product
                    )
                    locked.stock_on_hand = size_form.cleaned_data["quantity"]
                    locked.save(update_fields=["stock_on_hand"])
                    total = product.stock_sizes.aggregate(total=Sum("stock_on_hand"))["total"]
                    product.stock_on_hand = total or Decimal("0")
                    product.save(update_fields=["stock_on_hand", "updated_at"])
                messages.success(
                    request,
                    f"{size.label} is now {trim(locked.stock_on_hand)} {product.stock_unit}.",
                )
                return redirect("kayd_store:inventory_detail", pk=product.pk)
        size_forms = _size_adjust_forms(product, sizes, request.POST, posted_size)
    else:
        size_forms = []
        form = StockAdjustForm(request.POST or None, product=product)
        if request.method == "POST" and form.is_valid():
            product.stock_on_hand = form.cleaned_data["quantity"]
            product.save(update_fields=["stock_on_hand", "updated_at"])
            messages.success(request, f"{product.name} is now {product.stock_label()}.")
            return redirect("kayd_store:inventory_detail", pk=product.pk)
    incoming = (
        product.purchase_items.filter(received_quantity__lt=F("quantity"))
        .select_related("purchase", "purchase__supplier")
        .order_by("-purchase__purchase_date", "-id")
    )
    receipts = (
        product.purchase_items.filter(received_quantity__gt=0)
        .select_related("purchase", "purchase__supplier", "stock_size")
        .order_by("-purchase__purchase_date", "-id")
    )
    sold = product.sale_items.select_related("sale", "sale__account", "stock_size").order_by(
        "-sale__sale_date", "-id"
    )
    return render(
        request,
        "kayd_store/inventory_detail.html",
        {
            "product": product,
            "form": form,
            "size_forms": size_forms,
            "incoming": incoming,
            "receipts": receipts,
            "sold": sold,
            "show_errors": request.method == "POST",
        },
    )


def _sale_catalog():
    rows = []
    products = (
        Product.objects.select_related("category", "subcategory")
        .prefetch_related("sale_units", "stock_sizes__cartons")
        .order_by("name")
    )
    for product in products:
        units = list(product.sale_units.all())
        if not units:
            sale_units = [
                {
                    "quantity": "1",
                    "label": f"1 {product.stock_unit}",
                    "price": "0",
                }
            ]
        else:
            sale_units = [
                {
                    "quantity": trim(unit.quantity),
                    "label": f"{trim(unit.quantity)} {product.stock_unit}",
                    "price": format(unit.selling_price, "f"),
                }
                for unit in units
            ]
        rows.append(
            {
                "id": product.pk,
                "name": product.name,
                "brand": product.brand,
                "category": product.category.name,
                "subcategory": product.subcategory.name if product.subcategory_id else "",
                "stock_unit": product.stock_unit,
                "package": product.package_equation(),
                "selling_price": format(product.selling_price, "f"),
                "on_hand": trim(product.stock_on_hand),
                "in_stock": product.stock_on_hand > 0,
                "sale_units": sale_units,
                "stock_sizes": [
                    {
                        "id": size.pk,
                        "label": size.label,
                        "on_hand": trim(size.stock_on_hand),
                        "price": format(size.selling_price, "f"),
                        "per": int(size.pieces_per_carton or 1),
                        "carton": format(size.carton_price, "f"),
                        "cartons": size.full_cartons,
                        "loose": trim(size.loose_bottles),
                        "packs": [
                            {"pieces": carton.pieces, "price": format(carton.price, "f")}
                            for carton in size.cartons.all()
                        ],
                    }
                    for size in product.stock_sizes.all()
                ],
            }
        )
    return rows


def _sale_stock_needed(formset):
    needed = {}
    for item_form in formset.forms:
        cleaned = getattr(item_form, "cleaned_data", None)
        if not cleaned or cleaned.get("DELETE"):
            continue
        product = cleaned.get("product")
        quantity = cleaned.get("quantity")
        count = cleaned.get("count")
        if not product or quantity is None or count is None:
            continue
        taken = (Decimal(quantity) * Decimal(count)).quantize(Decimal("0.001"))
        needed[product.pk] = needed.get(product.pk, Decimal("0")) + taken
    return needed


def _sale_size_needed(formset):
    needed = {}
    for item_form in formset.forms:
        cleaned = getattr(item_form, "cleaned_data", None)
        if not cleaned or cleaned.get("DELETE"):
            continue
        size = cleaned.get("stock_size")
        quantity = cleaned.get("quantity")
        count = cleaned.get("count")
        if not size or quantity is None or count is None:
            continue
        taken = (Decimal(quantity) * Decimal(count)).quantize(Decimal("0.001"))
        needed[size.pk] = needed.get(size.pk, Decimal("0")) + taken
    return needed


def _money_or_zero(raw):
    text = str(raw or "").strip()
    if not text:
        return money(0)
    try:
        value = money(Decimal(text))
    except (InvalidOperation, ValueError):
        return money(0)
    return value if value > 0 else money(0)


def _posted_discount(request):
    raw = (request.POST.get("discount") or "").strip()
    if not raw:
        return money(0)
    try:
        value = money(Decimal(raw))
    except InvalidOperation:
        return None
    if value < 0:
        return None
    return value


def _unit_price_for_size(size_price, quantity):
    quantity = Decimal(quantity)
    if quantity <= 0:
        raise ValidationError("Choose a sell size.")
    return (Decimal(size_price) / quantity).quantize(Decimal("0.000001"))


def _set_sale_paid(sale, new_paid):
    """Match till payments to new_paid, keeping each account's share."""
    new_paid = money(new_paid)
    payments = list(sale.payments.select_for_update().select_related("account"))
    old = money(sum((row.amount for row in payments), Decimal("0")))
    if new_paid <= 0:
        for row in payments:
            row.delete()
    elif not payments:
        SalePayment.objects.create(sale=sale, account=sale.account, amount=new_paid)
    elif len(payments) == 1:
        payments[0].amount = new_paid
        payments[0].save()
    else:
        allocated = Decimal("0")
        for index, row in enumerate(payments):
            if index == len(payments) - 1:
                share = money(new_paid - allocated)
            else:
                share = money(Decimal(row.amount) / Decimal(old) * Decimal(new_paid)) if old else money(0)
                allocated += share
            if share <= 0:
                row.delete()
            else:
                row.amount = share
                row.save()
    sale.amount_paid = new_paid
    sale.save(update_fields=["amount_paid", "updated_at"])


def _paid_after_change(sale, old_total, old_paid, new_total):
    """Cash sales and fully paid receipts follow the new total. Credit keeps what was paid."""
    old_total = money(old_total)
    old_paid = money(old_paid)
    new_total = money(new_total)
    fully_paid = old_paid + Decimal("0.001") >= old_total
    if fully_paid or not sale.customer_id:
        return new_total
    if old_paid > new_total:
        return new_total
    return old_paid


def _posted_cart(request):
    total = request.POST.get("items-TOTAL_FORMS", "")
    if not total.isdigit():
        return []
    lines = []
    for index in range(int(total)):
        product = request.POST.get(f"items-{index}-product", "")
        if not product:
            continue
        lines.append(
            {
                "product": product,
                "quantity": request.POST.get(f"items-{index}-quantity", ""),
                "count": request.POST.get(f"items-{index}-count", ""),
                "unit_price": request.POST.get(f"items-{index}-unit_price", ""),
                "stock_size": request.POST.get(f"items-{index}-stock_size", ""),
            }
        )
    return lines


def _shop_accounts():
    return Account.objects.filter(name__in=SHOP_ACCOUNTS).order_by(
        Case(*[When(name=name, then=index) for index, name in enumerate(SHOP_ACCOUNTS)])
    )


def _split_account_amounts(request, prefix="pay"):
    """Read pay-<account_id> amounts from POST. Returns [(account, amount), ...]."""
    rows = []
    for account in _shop_accounts():
        raw = (request.POST.get(f"{prefix}-{account.pk}") or "").strip()
        if not raw:
            continue
        try:
            amount = Decimal(raw)
        except InvalidOperation:
            raise ValidationError(f"Enter a valid amount for {account.name}.")
        if amount < 0:
            raise ValidationError(f"{account.name} cannot be negative.")
        if amount == 0:
            continue
        rows.append((account, money(amount)))
    return rows


def _record_mobile_sms(request, splits, sale=None, payments_by_account=None):
    claim_pending_for_splits(
        splits,
        request.POST.getlist("sms_id"),
        sale=sale,
        payments_by_account=payments_by_account,
    )


def _inbox_text(request):
    raw = ""
    content_type = request.content_type or ""
    if "json" in content_type:
        import json

        try:
            payload = json.loads(request.body.decode() or "{}")
        except (json.JSONDecodeError, UnicodeDecodeError):
            payload = {}
        if isinstance(payload, dict):
            raw = payload.get("text") or payload.get("message") or payload.get("sms") or ""
    if not raw:
        raw = (
            request.POST.get("text")
            or request.POST.get("message")
            or request.POST.get("sms")
            or ""
        )
    if not raw and request.body and "json" not in content_type:
        raw = request.body.decode("utf-8", errors="ignore")
    return raw


def payment_sms_pending(request):
    rows = pending_sms().select_related("account").order_by("-id")[:20]
    return JsonResponse({"ok": True, "messages": [sms_payload(row) for row in rows]})


@csrf_exempt
@login_not_required
@require_POST
def payment_sms_inbox(request):
    token = (
        request.headers.get("X-Shop-Token")
        or request.POST.get("token")
        or request.GET.get("token")
    )
    if not inbox_token_ok(token):
        return JsonResponse({"ok": False, "error": "Bad token."}, status=403)
    try:
        saved = receive_payment_sms(_inbox_text(request))
    except ValidationError as error:
        return JsonResponse({"ok": False, "error": _validation_text(error)}, status=400)
    fresh = [row for row in saved if row.sale_id is None and row.customer_payment_id is None]
    return JsonResponse(
        {"ok": True, "new": len(fresh), "messages": [sms_payload(row) for row in fresh]}
    )


def payment_sms_list(request):
    if not user_can(request.user, "can_pos") and not user_can(request.user, "can_accounts"):
        return render(request, "kayd_store/not_allowed.html", status=403)
    rows = PaymentSms.objects.select_related(
        "account", "sale", "sale__customer", "customer_payment", "customer_payment__customer", "created_by"
    )[:200]
    return render(
        request,
        "kayd_store/payment_sms_list.html",
        {"rows": rows, "inbox_url": _sms_listen_url(request)},
    )


def _sms_listen_url(request):
    import socket

    ip = "127.0.0.1"
    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.connect(("8.8.8.8", 80))
        ip = sock.getsockname()[0]
        sock.close()
    except OSError:
        pass
    return f"http://{ip}:{request.get_port()}{reverse('kayd_store:payment_sms_inbox')}?token={sms_inbox_token()}"


def _pos_holds(request):
    session = getattr(request, "session", None)
    if session is None:
        return []
    return list(session.get("pos_holds") or [])


def _set_pos_holds(request, holds):
    session = getattr(request, "session", None)
    if session is None:
        return
    session["pos_holds"] = holds
    session.modified = True


def _new_pos_charge_token(request):
    """One-time token so a double Charge click cannot create two sales."""
    from uuid import uuid4

    token = str(uuid4())
    session = getattr(request, "session", None)
    if session is not None:
        pending = list(session.get("pos_charge_tokens") or [])
        pending.append(token)
        # Keep the list small — only the latest few POS pages matter.
        session["pos_charge_tokens"] = pending[-20:]
        session.modified = True
    return token


def _consume_pos_charge_token(request, token):
    """Return True once for a valid token; False if missing or already used."""
    token = (token or "").strip()
    session = getattr(request, "session", None)
    if not token or session is None:
        return False
    used = list(session.get("pos_used_charge_tokens") or [])
    if token in used:
        return False
    pending = list(session.get("pos_charge_tokens") or [])
    if token not in pending:
        return False
    used.append(token)
    session["pos_used_charge_tokens"] = used[-50:]
    session["pos_charge_tokens"] = [row for row in pending if row != token]
    session.modified = True
    # Persist before creating the sale so a second Charge click cannot reuse it.
    session.save()
    return True


def _hold_label(cart, customer_id):
    if customer_id:
        customer = Customer.objects.filter(pk=customer_id).first()
        if customer:
            return customer.name
    if cart:
        first = cart[0]
        product = Product.objects.filter(pk=first.get("product")).first()
        if product:
            extra = len(cart) - 1
            return product.name if extra <= 0 else f"{product.name} +{extra}"
    return "Held sale"


@require_POST
def pos_hold(request):
    """Park the current cart so another customer can be served."""
    import json

    try:
        payload = json.loads(request.body.decode("utf-8") or "{}")
    except json.JSONDecodeError:
        return JsonResponse({"ok": False, "error": "Invalid hold data."}, status=400)
    cart = payload.get("cart") or []
    if not cart:
        return JsonResponse({"ok": False, "error": "Cart is empty."}, status=400)
    customer_id = (payload.get("customer") or "").strip() or None
    hold = {
        "id": str(uuid4()),
        "saved_at": timezone.localtime().strftime("%H:%M"),
        "customer": customer_id or "",
        "label": _hold_label(cart, customer_id),
        "cart": cart,
        "account": payload.get("account") or "",
        "amount_paid": payload.get("amount_paid") or "",
        "delivered_by": (payload.get("delivered_by") or "").strip()[:120],
        "split_on": bool(payload.get("split_on")),
        "pays": payload.get("pays") or {},
        "item_count": sum(int(line.get("count") or 1) for line in cart),
        "discount": format(_money_or_zero(payload.get("discount")), "f"),
        "total": format(
            money(
                max(
                    Decimal("0"),
                    sum(
                        (
                            Decimal(str(line.get("quantity") or 0))
                            * Decimal(str(line.get("count") or 0))
                            * Decimal(str(line.get("unit_price") or 0))
                            for line in cart
                        ),
                        Decimal("0"),
                    )
                    - _money_or_zero(payload.get("discount")),
                )
            ),
            "f",
        ),
    }
    holds = _pos_holds(request)
    holds.insert(0, hold)
    _set_pos_holds(request, holds[:20])
    return JsonResponse({"ok": True, "hold": hold, "holds": holds[:20]})


@require_POST
def pos_hold_resume(request, hold_id):
    holds = _pos_holds(request)
    hold_key = str(hold_id)
    hold = next((row for row in holds if str(row.get("id")) == hold_key), None)
    if not hold:
        return JsonResponse({"ok": False, "error": "Held sale not found."}, status=404)
    holds = [row for row in holds if str(row.get("id")) != hold_key]
    _set_pos_holds(request, holds)
    return JsonResponse({"ok": True, "hold": hold, "holds": holds})


@require_POST
def pos_hold_discard(request, hold_id):
    hold_key = str(hold_id)
    holds = [row for row in _pos_holds(request) if str(row.get("id")) != hold_key]
    _set_pos_holds(request, holds)
    return JsonResponse({"ok": True, "holds": holds})


def _open_shift():
    return (
        Shift.objects.filter(status=Shift.OPEN)
        .select_related("opened_by")
        .first()
    )


def _cash_amount(raw):
    text = (raw or "").strip()
    if not text:
        return money(0)
    try:
        value = money(Decimal(text))
    except (InvalidOperation, ValueError):
        return None
    if value < 0:
        return None
    return value


def shift_home(request):
    shift = _open_shift()
    drawer = shift.drawer() if shift else None
    history = []
    for old in (
        Shift.objects.filter(status=Shift.CLOSED)
        .select_related("opened_by", "closed_by")
        .order_by("-closed_at", "-id")[:15]
    ):
        history.append({"shift": old, **old.drawer()})
    return render(
        request,
        "kayd_store/shift.html",
        {"shift": shift, "drawer": drawer, "history": history},
    )


@require_POST
def shift_open(request):
    opening = _cash_amount(request.POST.get("opening_cash"))
    target = "kayd_store:shift_home" if request.POST.get("next") == "shift" else "kayd_store:pos"
    if opening is None:
        messages.error(request, "Enter the cash in the drawer. / Geli lacagta khaanadda.")
        return redirect(target)
    if _open_shift() is not None:
        messages.error(request, "A shift is already open. / Shaqo hore ayaa furan.")
        return redirect(target)
    Shift.objects.create(
        opened_by=request.user,
        opening_cash=opening,
        opened_at=timezone.now(),
    )
    messages.success(request, "Shift opened. / Shaqada waa la furay.")
    return redirect(target)


@require_POST
def shift_close(request):
    counted_raw = (request.POST.get("closing_cash") or "").strip()
    counted = _cash_amount(counted_raw)
    if counted_raw == "" or counted is None:
        messages.error(request, "Count the cash in the drawer. / Tiriy lacagta khaanadda.")
        return redirect("kayd_store:shift_home")
    with transaction.atomic():
        shift = Shift.objects.select_for_update().filter(status=Shift.OPEN).first()
        if shift is None:
            messages.error(request, "No shift is open. / Shaqo furan ma jirto.")
            return redirect("kayd_store:shift_home")
        shift.status = Shift.CLOSED
        shift.closed_at = timezone.now()
        shift.closed_by = request.user
        shift.closing_cash = counted
        shift.closing_notes = (request.POST.get("closing_notes") or "").strip()
        shift.save()
        drawer = shift.drawer()
    messages.success(
        request,
        f"Shift closed. Counted ${counted}. Expected ${drawer['expected']}.",
    )
    return redirect("kayd_store:shift_home")


def pos(request):
    if not Product.objects.exists():
        return render(request, "kayd_store/pos.html", {"needs_setup": True})
    ensure_shop_accounts()
    if request.method == "POST" and _open_shift() is None:
        messages.error(
            request,
            "Open a shift before selling. / Fur shift ka hor intaadan iibin.",
        )
        return redirect("kayd_store:pos")
    form = SaleForm(request.POST or None)
    formset = SaleItemFormSet(request.POST or None, instance=Sale(), prefix="items")
    duplicate_charge = False
    if request.method == "POST":
        if not _consume_pos_charge_token(request, request.POST.get("charge_token")):
            # Same Charge click (or browser retry) already created a sale — do not charge again.
            duplicate_charge = True
            last = (
                Sale.objects.select_related("account", "customer")
                .order_by("-pk")
                .first()
            )
            if last is not None:
                messages.info(
                    request,
                    "That charge was already saved. Opening the last invoice.",
                )
                pos_url = reverse("kayd_store:pos")
                return HttpResponseRedirect(f"{pos_url}?print={last.pk}")
            messages.warning(
                request,
                "That charge was already submitted. Check Recent charges.",
            )
            return HttpResponseRedirect(reverse("kayd_store:pos"))
    if (
        request.method == "POST"
        and not duplicate_charge
        and form.is_valid()
        and formset.is_valid()
    ):
        needed = _sale_stock_needed(formset)
        size_needed = _sale_size_needed(formset)
        saved = None
        short = None
        short_message = None
        with transaction.atomic():
            products = {
                product.pk: product
                for product in Product.objects.filter(pk__in=needed)
            }
            for product_id, taken in needed.items():
                product = products[product_id]
                if product.stock_on_hand < taken:
                    short = product
                    break
            if short is None:
                for size_id, taken in size_needed.items():
                    size = (
                        ProductStockSize.objects.select_for_update()
                        .select_related("product")
                        .get(pk=size_id)
                    )
                    if size.stock_on_hand < taken:
                        short_message = (
                            f"Not enough {size.label} of {size.product.name} on hand "
                            f"({trim(size.stock_on_hand)} {size.product.stock_unit})."
                        )
                        break
            if short is None and short_message is None:
                try:
                    splits = _split_account_amounts(request, prefix="pay")
                except ValidationError as error:
                    form.add_error(None, _validation_text(error))
                    splits = None
                if splits is not None:
                    saved = form.save(commit=False)
                    saved.total = money(0)
                    saved.amount_paid = money(0)
                    if splits:
                        saved.account = max(splits, key=lambda row: row[1])[0]
                    if saved.account_id is None:
                        form.add_error("account", "Choose Saad, eDahab, or Cash.")
                        saved = None
                    else:
                        saved.shift = Shift.objects.filter(status=Shift.OPEN).first()
                        saved.save()
                        formset.instance = saved
                        formset.save()
                        total = money(
                            saved.items.aggregate(total=Sum("line_total"))["total"]
                        )
                        discount = _posted_discount(request)
                        if discount is None:
                            form.add_error(None, "Enter a valid discount.")
                            transaction.set_rollback(True)
                            saved = None
                        elif discount > total:
                            form.add_error(None, "Discount cannot be more than the sale.")
                            transaction.set_rollback(True)
                            saved = None
                        else:
                            saved.discount = discount
                            saved.total = money(total - discount)
                            if splits:
                                paid = money(
                                    sum((amount for _account, amount in splits), Decimal("0"))
                                )
                            else:
                                paid = form.cleaned_data.get("amount_paid")
                                if paid is None or paid == "":
                                    paid = saved.total
                                paid = money(paid)
                                if paid > 0:
                                    splits = [(saved.account, paid)]
                        if saved is None:
                            pass
                        elif paid > saved.total:
                            form.add_error(
                                "amount_paid", "Paid cannot be more than the total."
                            )
                            transaction.set_rollback(True)
                            saved = None
                        elif paid < saved.total and not saved.customer_id:
                            form.add_error(
                                "customer",
                                "Choose a customer when the sale is not paid in full.",
                            )
                            transaction.set_rollback(True)
                            saved = None
                        else:
                            saved.amount_paid = paid
                            saved.save()
                            try:
                                _record_mobile_sms(request, splits, sale=saved)
                            except ValidationError as error:
                                form.add_error(None, _validation_text(error))
                                transaction.set_rollback(True)
                                saved = None
                            if saved is not None:
                                for account, amount in splits:
                                    SalePayment.objects.create(
                                        sale=saved, account=account, amount=amount
                                    )
                            if saved is not None:
                                for product_id, taken in needed.items():
                                    Product.objects.filter(pk=product_id).update(
                                        stock_on_hand=F("stock_on_hand") - taken
                                    )
                                for item in saved.items.select_related("product", "stock_size"):
                                    if item.stock_size_id:
                                        ProductStockSize.objects.filter(pk=item.stock_size_id).update(
                                            stock_on_hand=F("stock_on_hand") - item.stock_taken
                                        )
                                    for batch, qty in consume_batches(
                                        item.product, item.stock_taken, item.stock_size
                                    ):
                                        SaleStockUse.objects.create(
                                            sale_item=item, batch=batch, quantity=qty
                                        )
        if saved is not None:
            parts = [
                f"{row.account.name} ${row.amount}"
                for row in saved.payments.select_related("account")
            ]
            label = " · ".join(parts) if parts else saved.account.name
            if saved.customer_id and saved.amount_paid <= 0:
                messages.success(
                    request,
                    f"Given on credit. {saved.customer.name} owes ${saved.due}.",
                )
            elif saved.customer_id and saved.amount_paid < saved.total:
                messages.success(
                    request,
                    f"Paid ${saved.amount_paid}. ${saved.due} is on credit for {saved.customer.name}.",
                )
            else:
                messages.success(request, f"Charged ${saved.total}. {label}.")
            # Back to an empty POS; the page will open the invoice for printing.
            pos_url = reverse("kayd_store:pos")
            return HttpResponseRedirect(f"{pos_url}?print={saved.pk}")
        if short is not None:
            form.add_error(
                None,
                f"Not enough {short.name} on hand ({short.stock_label()}).",
            )
        elif short_message:
            form.add_error(None, short_message)
    charge_token = _new_pos_charge_token(request)
    shop = get_shop_settings()
    response = render(
        request,
        "kayd_store/pos.html",
        {
            "form": form,
            "formset": formset,
            "needs_setup": False,
            "show_errors": request.method == "POST",
            "products_json": _sale_catalog(),
            "cart_json": _posted_cart(request) if request.method == "POST" else [],
            "accounts": _shop_accounts(),
            "customers": Customer.objects.order_by("name"),
            "customers_json": [
                _customer_pos_payload(customer)
                for customer in Customer.objects.order_by("name")
            ],
            "sale_date": request.POST.get("sale_date") or date.today().isoformat(),
            "recent": Sale.objects.select_related("account", "customer")[:8],
            "held_sales": _pos_holds(request),
            "charge_token": charge_token,
            "print_sale_id": request.GET.get("print") or "",
            "shop_name": shop.shop_name,
            "shop_phone": shop.shop_phone,
            "open_shift": _open_shift(),
        },
    )
    # Stop the browser from restoring a filled cart when using Back.
    response["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
    response["Pragma"] = "no-cache"
    return response


def _customer_book(customer):
    """Sales and account payments in the order they happened.

    A payment recorded earlier the same day comes before a later sale.
    """
    rows = []
    sales = customer.sales.select_related("account").prefetch_related(
        "items__product", "payments__account"
    )
    for sale in sales:
        rows.append((sale.sale_date, sale.created_at, 0, sale.pk, "sale", sale))
    for payment in customer.payments.select_related("account"):
        rows.append(
            (payment.payment_date, payment.created_at, 1, payment.pk, "payment", payment)
        )
    for loan in customer.loans.select_related("account"):
        rows.append((loan.loan_date, loan.created_at, 0, loan.pk, "loan", loan))
    rows.sort()
    return rows


def _customer_ledger(customer):
    """Chronological shopping + payments with running balance."""
    events = []
    for business_date, created_at, kind_order, pk, kind, payload in _customer_book(customer):
        if kind == "sale":
            events.append(
                {
                    "kind": "sale",
                    "date": business_date,
                    "sort": (business_date, created_at, kind_order, pk),
                    "sale": payload,
                    "delta": money(payload.due),
                }
            )
        elif kind == "loan":
            events.append(
                {
                    "kind": "loan",
                    "date": business_date,
                    "sort": (business_date, created_at, kind_order, pk),
                    "loan": payload,
                    "delta": money(payload.amount),
                }
            )
        else:
            events.append(
                {
                    "kind": "payment",
                    "date": business_date,
                    "sort": (business_date, created_at, kind_order, pk),
                    "payment": payload,
                    "delta": money(-payload.amount),
                }
            )
    running = money(customer.opening_balance)
    days = []
    current_day = None
    for event in events:
        running = money(running + event["delta"])
        event["balance"] = running
        if current_day is None or current_day["date"] != event["date"]:
            current_day = {"date": event["date"], "events": []}
            days.append(current_day)
        current_day["events"].append(event)
    days.reverse()
    for day in days:
        day["events"].reverse()
    return days


def _sale_customer_balances(sale):
    """Previous balance before this sale, and balance due after it."""
    previous = money(0)
    if not sale.customer_id:
        return {
            "previous_balance": previous,
            "balance_due": money(sale.due),
        }
    customer = sale.customer
    running = money(customer.opening_balance)
    for _date, _created, _order, pk, kind, payload in _customer_book(customer):
        if kind == "sale" and pk == sale.pk:
            return {
                "previous_balance": running,
                "balance_due": money(running + sale.due),
            }
        if kind == "sale":
            running = money(running + payload.due)
        elif kind == "loan":
            running = money(running + payload.amount)
        else:
            running = money(running - payload.amount)
    return {
        "previous_balance": running,
        "balance_due": money(running + sale.due),
    }


def pos_detail(request, pk):
    sale = get_object_or_404(
        Sale.objects.select_related("account", "customer").prefetch_related(
            "items__product", "payments__account"
        ),
        pk=pk,
    )
    balances = _sale_customer_balances(sale)
    return render(
        request,
        "kayd_store/pos_detail.html",
        {"sale": sale, **balances},
    )


def pos_invoice(request, pk):
    sale = get_object_or_404(
        Sale.objects.select_related("account", "customer").prefetch_related(
            "items__product", "payments__account"
        ),
        pk=pk,
    )
    balances = _sale_customer_balances(sale)
    shop = get_shop_settings()
    item_count = sale.items.count()
    blank_rows = range(max(0, 8 - item_count))
    return render(
        request,
        "kayd_store/invoice.html",
        {
            "sale": sale,
            "shop_name": shop.shop_name,
            "shop_phone": shop.shop_phone,
            "currency_code": shop.currency_code,
            "currency_symbol": shop.currency_symbol,
            "pay_accounts": [
                a for a in _shop_accounts() if a.phone and a.name != "Cash"
            ],
            "blank_rows": blank_rows,
            **balances,
        },
    )


@require_POST
def pos_delete(request, pk):
    sale = get_object_or_404(Sale.objects.prefetch_related("items"), pk=pk)
    with transaction.atomic():
        restore_sale_stock(sale)
        sale.delete()
    messages.success(request, "Charge removed. The stock was put back.")
    return redirect("kayd_store:pos")


def sale_list(request):
    query = (request.GET.get("q") or "").strip()
    sales = Sale.objects.select_related("account", "customer").order_by("-sale_date", "-id")
    if query:
        filters = models_Q(customer__name__icontains=query) | models_Q(customer__phone__icontains=query)
        if query.isdigit():
            filters = filters | models_Q(pk=int(query))
        sales = sales.filter(filters)
    return render(
        request,
        "kayd_store/sale_list.html",
        {"sales": sales, "query": query},
    )


def _sale_choice_catalog():
    products = Product.objects.prefetch_related("sale_units", "stock_sizes__cartons").order_by("name")
    choices = []
    for product in products:
        sizes = list(product.stock_sizes.all())
        for unit in product.sale_units.all():
            price = (
                unit.selling_price
                if unit.selling_price
                else money(unit.quantity * product.selling_price)
            )
            if sizes:
                for size in sizes:
                    size_price = price
                    if size.selling_price:
                        size_price = money(size.selling_price * unit.quantity)
                    choices.append(
                        {
                            "product": product,
                            "quantity": unit.quantity,
                            "size_id": size.pk,
                            "label": (
                                f"{product.name} — {size.label} — "
                                f"{trim(unit.quantity)} {product.stock_unit}"
                            ),
                            "price": size_price,
                        }
                    )
            else:
                choices.append(
                    {
                        "product": product,
                        "quantity": unit.quantity,
                        "size_id": "",
                        "label": f"{product.name} — {trim(unit.quantity)} {product.stock_unit}",
                        "price": price,
                    }
                )
        for size in sizes:
            packs = list(size.cartons.all())
            if not packs and size.pieces_per_carton > 1 and size.carton_price:
                packs = [size]
            for pack in packs:
                pieces = pack.pieces if hasattr(pack, "pieces") else pack.pieces_per_carton
                price = pack.price if hasattr(pack, "price") else pack.carton_price
                if pieces <= 1 or not price:
                    continue
                choices.append(
                    {
                        "product": product,
                        "quantity": Decimal(pieces),
                        "size_id": size.pk,
                        "label": f"{product.name} — {size.label} carton of {pieces}",
                        "price": price,
                    }
                )
    return choices


def _consume_new_sale_stock(sale):
    for item in sale.items.select_related("product", "stock_size"):
        product = Product.objects.select_for_update().get(pk=item.product_id)
        if product.stock_on_hand < item.stock_taken:
            raise ValidationError(
                f"Not enough {product.name} on hand ({product.stock_label()})."
            )
        if item.stock_size_id:
            size = ProductStockSize.objects.select_for_update().get(pk=item.stock_size_id)
            if size.product_id != product.pk:
                raise ValidationError(f"Choose a size of {product.name}.")
            if size.stock_on_hand < item.stock_taken:
                raise ValidationError(
                    f"Not enough {size.label} of {product.name} on hand "
                    f"({trim(size.stock_on_hand)} {product.stock_unit})."
                )
        elif product.stock_sizes.exists():
            raise ValidationError(f"Choose the size of {product.name} you are selling.")
        Product.objects.filter(pk=product.pk).update(
            stock_on_hand=F("stock_on_hand") - item.stock_taken
        )
        if item.stock_size_id:
            ProductStockSize.objects.filter(pk=item.stock_size_id).update(
                stock_on_hand=F("stock_on_hand") - item.stock_taken
            )
        for batch, qty in consume_batches(product, item.stock_taken, item.stock_size):
            SaleStockUse.objects.create(sale_item=item, batch=batch, quantity=qty)


def _posted_new_sale_lines(post):
    indexes = []
    for key in post:
        if not key.startswith("new-") or not key.endswith("-choice"):
            continue
        middle = key[len("new-"): -len("-choice")]
        if middle.isdigit():
            indexes.append(int(middle))
    lines = []
    for index in sorted(set(indexes)):
        choice = (post.get(f"new-{index}-choice") or "").strip()
        count = (post.get(f"new-{index}-count") or "").strip()
        price = (post.get(f"new-{index}-price") or "").strip()
        if not choice or not count:
            continue
        parts = choice.split(":")
        if len(parts) < 2:
            continue
        product_id, quantity = parts[0], parts[1]
        size_id = parts[2] if len(parts) > 2 else ""
        lines.append((product_id, quantity, count, price, size_id))
    return lines


def _sale_edit_catalog(choices):
    catalog = []
    for choice in choices:
        value = f"{choice['product'].pk}:{trim(choice['quantity'])}"
        if choice["size_id"]:
            value = f"{value}:{choice['size_id']}"
        catalog.append(
            {
                "value": value,
                "name": choice["product"].name,
                "label": choice["label"],
                "price": f"{money(choice['price']):.2f}",
            }
        )
    return catalog


def pos_edit(request, pk):
    sale = get_object_or_404(
        Sale.objects.select_related("account", "customer").prefetch_related("items__product"),
        pk=pk,
    )
    choices = _sale_choice_catalog()
    if request.method == "POST":
        try:
            with transaction.atomic():
                sale = Sale.objects.select_for_update().get(pk=pk)
                old_total = money(sale.total)
                old_paid = money(sale.amount_paid)
                restore_sale_stock(sale)
                sale.items.all().delete()
                kept = []
                for key, raw_count in request.POST.items():
                    if not key.startswith("count-"):
                        continue
                    item_id = key.split("-", 1)[1]
                    if request.POST.get(f"remove-{item_id}"):
                        continue
                    if not item_id.isdigit():
                        continue
                    # Existing lines are posted as count-<pk> with product and size hidden.
                    product_id = request.POST.get(f"product-{item_id}", "")
                    quantity = request.POST.get(f"quantity-{item_id}", "")
                    price = request.POST.get(f"price-{item_id}", "")
                    if not product_id or not quantity or not str(raw_count).strip():
                        continue
                    size_id = request.POST.get(f"stock-size-{item_id}", "")
                    kept.append((product_id, quantity, raw_count, price, size_id))
                kept.extend(_posted_new_sale_lines(request.POST))
                if not kept:
                    raise ValidationError("Leave at least one item on the sale.")
                discount = _posted_discount(request)
                if discount is None:
                    raise ValidationError("Enter a valid discount.")
                for product_id, quantity, count, price, size_id in kept:
                    product = Product.objects.get(pk=int(product_id))
                    quantity = Decimal(quantity)
                    count = Decimal(count)
                    if count <= 0:
                        raise ValidationError("How many must be greater than zero.")
                    if price == "":
                        unit = product.sale_units.filter(quantity=quantity).first()
                        price = unit.selling_price if unit and unit.selling_price else product.selling_price
                    size = None
                    if str(size_id).isdigit():
                        size = ProductStockSize.objects.filter(
                            pk=int(size_id), product=product
                        ).first()
                        if size is None:
                            raise ValidationError(f"Choose a size of {product.name}.")
                    SaleItem.objects.create(
                        sale=sale,
                        product=product,
                        stock_size=size,
                        quantity=quantity,
                        count=count,
                        unit_price=_unit_price_for_size(price, quantity),
                        stock_unit=product.stock_unit,
                    )
                _consume_new_sale_stock(sale)
                gross = money(sale.items.aggregate(total=Sum("line_total"))["total"])
                if discount > gross:
                    raise ValidationError("Discount cannot be more than the sale.")
                new_total = money(gross - discount)
                new_paid = _paid_after_change(sale, old_total, old_paid, new_total)
                sale.discount = discount
                sale.total = new_total
                sale.amount_paid = new_paid
                sale.delivered_by = (request.POST.get("delivered_by") or "").strip()[:120]
                sale.save()
                _set_sale_paid(sale, new_paid)
        except Product.DoesNotExist:
            messages.error(request, "That product is no longer in the shop.")
        except InvalidOperation:
            messages.error(request, "Enter a valid number.")
        except ValidationError as error:
            messages.error(request, _validation_text(error))
        else:
            messages.success(request, "Sale updated. Stock and the paying account were adjusted.")
            return redirect("kayd_store:pos_detail", pk=sale.pk)
        sale = get_object_or_404(
            Sale.objects.select_related("account", "customer").prefetch_related("items__product"),
            pk=pk,
        )
    rows = []
    for item in sale.items.all():
        each = money(Decimal(item.line_total) / Decimal(item.count)) if item.count else money(0)
        rows.append({"item": item, "each": each})
    return render(
        request,
        "kayd_store/pos_edit.html",
        {
            "sale": sale,
            "rows": rows,
            "catalog": _sale_edit_catalog(choices),
        },
    )


@require_POST
def pos_return(request, pk):
    sale = get_object_or_404(Sale.objects.prefetch_related("items"), pk=pk)
    try:
        with transaction.atomic():
            sale = Sale.objects.select_for_update().get(pk=pk)
            old_total = money(sale.total)
            old_paid = money(sale.amount_paid)
            old_discount = money(sale.discount)
            old_gross = money(old_total + old_discount)
            paid_names = list(
                sale.payments.select_related("account").values_list("account__name", flat=True)
            )
            returned = False
            for item in list(sale.items.select_related("product")):
                raw = (request.POST.get(f"return-{item.pk}") or "").strip()
                if not raw:
                    continue
                count = Decimal(raw)
                if count <= 0:
                    continue
                if count > item.count:
                    raise ValidationError(
                        f"You can return at most {trim(item.count)} of {item.product.name}."
                    )
                returned = True
                content = (Decimal(item.quantity) * count).quantize(Decimal("0.001"))
                restore_item_content(item, content)
                if count == item.count:
                    item.delete()
                else:
                    item.count = (Decimal(item.count) - count).quantize(Decimal("0.001"))
                    item.save()
            if not returned:
                raise ValidationError("Enter how many to return.")
            gross = money(sale.items.aggregate(total=Sum("line_total"))["total"])
            if old_gross > 0:
                discount = money(old_discount * (gross / old_gross))
            else:
                discount = money(0)
            if discount > gross:
                discount = gross
            new_total = money(gross - discount)
            new_paid = _paid_after_change(sale, old_total, old_paid, new_total)
            refund = money(old_paid - new_paid)
            sale.discount = discount
            sale.total = new_total
            sale.amount_paid = new_paid
            sale.save()
            _set_sale_paid(sale, new_paid)
    except InvalidOperation:
        messages.error(request, "Enter a valid number.")
        return redirect("kayd_store:pos_detail", pk=pk)
    except ValidationError as error:
        messages.error(request, _validation_text(error))
        return redirect("kayd_store:pos_detail", pk=pk)
    if refund > 0:
        where = ", ".join(paid_names) or sale.account.name
        messages.success(
            request,
            f"Returned. ${trim(refund)} went back to {where}.",
        )
    else:
        messages.success(request, "Returned. Stock is back and the amount due was updated.")
    return redirect("kayd_store:pos_detail", pk=sale.pk)


def expense_list(request):
    ensure_shop_accounts()
    expenses = Expense.objects.select_related("account")
    expense_total = expenses.aggregate(total=Sum("amount"))["total"] or Decimal("0")
    return render(
        request,
        "kayd_store/expense_list.html",
        {"expenses": expenses, "expense_total": expense_total},
    )


def expense_create(request):
    ensure_shop_accounts()
    form = ExpenseForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        expense = form.save()
        messages.success(request, "Expense saved.")
        return redirect("kayd_store:account_detail", pk=expense.account_id)
    return render(
        request,
        "kayd_store/form.html",
        {"form": form, "title": "Add expense", "needs_setup": False},
    )


def expense_edit(request, pk):
    expense = get_object_or_404(Expense, pk=pk)
    form = ExpenseForm(request.POST or None, instance=expense)
    if request.method == "POST" and form.is_valid():
        form.save()
        messages.success(request, "Expense saved.")
        return redirect("kayd_store:account_detail", pk=expense.account_id)
    return render(
        request,
        "kayd_store/form.html",
        {"form": form, "title": "Edit expense", "needs_setup": False},
    )


@require_POST
def expense_delete(request, pk):
    expense = get_object_or_404(Expense, pk=pk)
    account_id = expense.account_id
    expense.delete()
    messages.success(request, "Expense deleted.")
    return redirect("kayd_store:account_detail", pk=account_id)


def _starts_with_q(*fields, query):
    """Match values that begin with query, or have a word beginning with query."""
    query = (query or "").strip()
    if not query:
        return models_Q()
    parts = models_Q()
    for field in fields:
        parts |= models_Q(**{f"{field}__istartswith": query})
        parts |= models_Q(**{f"{field}__icontains": f" {query}"})
        parts |= models_Q(**{f"{field}__icontains": f"-{query}"})
    return parts


def customer_list(request):
    query = (request.GET.get("q") or "").strip()
    customers = Customer.objects.all()
    if query:
        customers = customers.filter(_starts_with_q("name", "phone", "address", query=query))
    account_customers = customers.filter(is_walk=False).order_by("name")
    walk_customers = customers.filter(is_walk=True).order_by("name")
    return render(
        request,
        "kayd_store/customer_list.html",
        {
            "account_customers": account_customers,
            "walk_customers": walk_customers,
            "q": query,
            "has_customers": customers.exists(),
        },
    )


def customer_create(request):
    form = CustomerForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        customer = form.save()
        messages.success(request, "Customer saved.")
        return redirect("kayd_store:customer_detail", pk=customer.pk)
    return render(
        request,
        "kayd_store/form.html",
        {"form": form, "title": "Add account customer", "needs_setup": False},
    )


def _customer_pos_payload(customer):
    return {
        "id": customer.pk,
        "name": customer.name,
        "phone": customer.phone or "",
        "address": customer.address or "",
        "balance": format(customer.current_balance, "f"),
        "is_walk": bool(customer.is_walk),
        "sales_count": customer.sales.count(),
        "last_sale": (
            customer.sales.order_by("-sale_date", "-id")
            .values_list("sale_date", flat=True)
            .first()
        ),
    }


@require_POST
def customer_quick_create(request):
    """Save a walk-in name + phone from POS so they can be searched later."""
    name = (request.POST.get("name") or "").strip()
    phone = (request.POST.get("phone") or "").strip()
    if not name:
        return JsonResponse({"ok": False, "error": "Enter the walk customer name."}, status=400)
    if phone:
        existing = Customer.objects.filter(phone__iexact=phone).first()
        if existing:
            return JsonResponse(
                {
                    "ok": True,
                    "existing": True,
                    "customer": _customer_pos_payload(existing),
                }
            )
    customer = Customer(
        name=name,
        phone=phone,
        opening_balance=money(0),
        is_walk=True,
        notes="Walk customer (saved from POS)",
    )
    try:
        customer.save()
    except ValidationError as error:
        return JsonResponse(
            {"ok": False, "error": _validation_text(error)},
            status=400,
        )
    return JsonResponse(
        {"ok": True, "existing": False, "customer": _customer_pos_payload(customer)}
    )


def customer_edit(request, pk):
    customer = get_object_or_404(Customer, pk=pk)
    form = CustomerForm(request.POST or None, instance=customer)
    if request.method == "POST" and form.is_valid():
        form.save()
        messages.success(request, "Customer saved.")
        return redirect("kayd_store:customer_detail", pk=customer.pk)
    return render(
        request,
        "kayd_store/form.html",
        {"form": form, "title": "Edit customer", "needs_setup": False},
    )


@require_POST
def customer_remind(request, pk):
    customer = get_object_or_404(Customer, pk=pk)
    raw = (request.POST.get("remind_on") or "").strip()
    if not raw:
        customer.remind_on = None
        messages.success(request, f"Reminder cleared for {customer.name}.")
    else:
        try:
            customer.remind_on = date.fromisoformat(raw)
        except ValueError:
            messages.error(request, "Enter a real date.")
            return redirect("kayd_store:customer_detail", pk=customer.pk)
        messages.success(
            request,
            f"Reminder set for {customer.name} on {customer.remind_on.strftime('%d %b %Y')}.",
        )
    customer.save(update_fields=["remind_on", "updated_at"])
    nxt = _safe_next(request, request.POST.get("next"))
    if nxt:
        return redirect(nxt)
    return redirect("kayd_store:customer_detail", pk=customer.pk)


def customer_statement(request, pk):
    customer = get_object_or_404(Customer, pk=pk)
    shop = get_shop_settings()
    sales = (
        customer.sales.prefetch_related("items__product", "payments__account")
        .order_by("sale_date", "id")
    )
    payments = customer.payments.select_related("account").order_by("payment_date", "id")
    return render(
        request,
        "kayd_store/customer_statement.html",
        {
            "customer": customer,
            "facts": _customer_money_facts(customer),
            "sales": sales,
            "payments": payments,
            "loans": customer.loans.select_related("account").order_by("loan_date", "id"),
            "shop": shop,
            "today": date.today(),
            "balance": customer.current_balance,
        },
    )


def customer_detail(request, pk):
    ensure_shop_accounts()
    customer = get_object_or_404(Customer, pk=pk)
    auto_made = _apply_auto_takes(customer)
    if auto_made:
        messages.success(
            request,
            f"Auto take recorded {auto_made} day{'' if auto_made == 1 else 's'} for {customer.name}.",
        )
    plan = CustomerDailyPlan.objects.filter(customer=customer).first()
    ledger_days = _customer_ledger(customer)
    last_sale = customer.sales.order_by("-sale_date", "-id").first()
    daily_shillings = customer.daily_shillings()
    pill_balance = customer.pill_balance()
    shilling_pot = shillings_remaining(customer)
    pill_days = int(shilling_pot // daily_shillings) if daily_shillings else 0
    return render(
        request,
        "kayd_store/customer_detail.html",
        {
            "customer": customer,
            "ledger_days": ledger_days,
            "last_sale": last_sale,
            "sales_count": customer.sales.count(),
            "accounts": _shop_accounts(),
            "today": timezone.localdate().isoformat(),
            "daily_shillings": daily_shillings,
            "take_mode": plan.take_mode if plan else CustomerDailyPlan.MANUAL,
            "pill_balance": pill_balance,
            "pill_days": pill_days,
            "give_today_label": shillings_text(daily_shillings) if daily_shillings else "",
            "shillings_left_label": shillings_text(shilling_pot) if shilling_pot else "",
            "pots": pill_rate_pots(customer),
            "daily_entries": customer.daily_entries.select_related("account", "source")[:40],
            "pill_caught": customer.daily_entries.filter(kind=CustomerDailyEntry.DEPOSIT)
            .values("account__name", "account__phone")
            .annotate(total=Sum("amount"))
            .order_by("account__name"),
        },
    )


def _entry_date(raw):
    text = (raw or "").strip()
    if not text:
        return timezone.localdate()
    try:
        return date.fromisoformat(text)
    except ValueError:
        raise ValidationError("Enter a valid date.")


def _posted_amount(raw, label):
    text = (raw or "").strip()
    if not text:
        raise ValidationError(f"Enter {label}.")
    try:
        return money(Decimal(text))
    except (InvalidOperation, ValueError):
        raise ValidationError(f"Enter a valid amount for {label}.")


def _daily_account(request):
    account_id = (request.POST.get("account") or "").strip()
    if not account_id:
        raise ValidationError("Choose Saad, eDahab, or Cash.")
    return get_object_or_404(Account, pk=account_id, name__in=SHOP_ACCOUNTS)


def _gave_message(entry):
    rate = ""
    if entry.source_id and entry.source.rate_label:
        rate = f" at $1 = {entry.source.rate_label}"
    return f"Gave {entry.shilling_label} SLSh{rate}. Deducted ${entry.amount}."


def _posted_pot(request):
    raw = (request.POST.get("deposit_pot") or "").strip()
    if not raw:
        return None
    if not raw.isdigit():
        raise ValidationError("Choose which deposit rate to pay from.")
    return int(raw)


def _give_shillings(customer, when, shillings, account, notes, days=1, deposit_id=None):
    """Give shillings from one deposit only, at that deposit's own rate."""
    shillings = money(shillings)
    if shillings <= 0:
        raise ValidationError("Enter the shillings to give.")
    if customer.pill_balance() <= 0:
        raise ValidationError(
            f"Only ${customer.pill_balance()} is left in the pill fund."
        )
    chosen, usd = charge_one_rate(customer, shillings, deposit_id)
    pay_account = chosen["account"] or account
    if pay_account is None or pay_account.name not in SHOP_ACCOUNTS:
        raise ValidationError("Choose Saad, eDahab, or Cash.")
    customer.daily_entries.filter(
        kind=CustomerDailyEntry.MISSED, entry_date=when
    ).delete()
    return CustomerDailyEntry.objects.create(
        customer=customer,
        account=pay_account,
        kind=CustomerDailyEntry.TAKE,
        entry_date=when,
        amount=usd,
        days=days,
        notes=notes,
        shillings=shillings,
        source_id=chosen["id"],
    )


@require_POST
def customer_daily(request, pk):
    ensure_shop_accounts()
    customer = get_object_or_404(Customer, pk=pk)
    action = (request.POST.get("action") or "").strip()
    try:
        with transaction.atomic():
            customer = Customer.objects.select_for_update().get(pk=customer.pk)
            if action == "rate":
                amount = _posted_amount(
                    request.POST.get("daily_shillings"), "how many shillings to give each day"
                )
                if amount < Decimal("0.01"):
                    raise ValidationError("Daily shillings must be more than zero.")
                plan, _created = CustomerDailyPlan.objects.get_or_create(customer=customer)
                posted_mode = (request.POST.get("take_mode") or "").strip()
                if posted_mode not in (CustomerDailyPlan.MANUAL, CustomerDailyPlan.AUTO):
                    posted_mode = plan.take_mode
                turning_on = (
                    posted_mode == CustomerDailyPlan.AUTO
                    and plan.take_mode != CustomerDailyPlan.AUTO
                )
                plan.daily_shillings = amount
                plan.take_mode = posted_mode
                if turning_on:
                    plan.auto_since = timezone.localdate()
                plan.save()
                if plan.take_mode == CustomerDailyPlan.AUTO:
                    _apply_auto_takes(customer)
                    messages.success(
                        request,
                        f"Each day, give {shillings_text(amount)} SLSh. The account deducts the dollars.",
                    )
                else:
                    messages.success(
                        request,
                        f"Each day, give {shillings_text(amount)} SLSh when you press the button.",
                    )
            elif action == "deposit":
                when = _entry_date(request.POST.get("entry_date"))
                amount = _posted_amount(request.POST.get("amount"), "the deposit")
                rate = _posted_amount(
                    request.POST.get("exchange_rate"), "how many shillings for $1"
                )
                account = _daily_account(request)
                entry = CustomerDailyEntry.objects.create(
                    customer=customer,
                    account=account,
                    kind=CustomerDailyEntry.DEPOSIT,
                    entry_date=when,
                    amount=amount,
                    exchange_rate=rate,
                )
                messages.success(
                    request,
                    f"Caught ${amount} in {account.name}. Give {entry.shilling_label} shillings.",
                )
            elif action == "take":
                when = _entry_date(request.POST.get("entry_date"))
                if customer.daily_entries.filter(
                    kind=CustomerDailyEntry.TAKE, entry_date=when
                ).exists() or _advance_covers(customer, when):
                    raise ValidationError(
                        "That day already has a take. Use Advance or Delay if they need more."
                    )
                amount = customer.daily_shillings()
                if amount <= 0:
                    raise ValidationError("Set how many shillings to give each day.")
                account = _daily_account(request)
                entry = _give_shillings(
                    customer, when, amount, account, "Today", deposit_id=_posted_pot(request)
                )
                messages.success(request, _gave_message(entry))
            elif action == "delay":
                when = _entry_date(request.POST.get("entry_date"))
                amount = customer.daily_shillings()
                if amount <= 0:
                    raise ValidationError("Set how many shillings to give each day.")
                account = _daily_account(request)
                entry = _give_shillings(
                    customer, when, amount, account, "Delay", deposit_id=_posted_pot(request)
                )
                messages.success(request, _gave_message(entry))
            elif action == "advance":
                when = _entry_date(request.POST.get("entry_date"))
                days_raw = (request.POST.get("days") or "").strip()
                try:
                    days = int(days_raw)
                except ValueError:
                    raise ValidationError("Enter how many days as a whole number.")
                if days < 1:
                    raise ValidationError("Enter at least 1 day.")
                daily = customer.daily_shillings()
                if daily <= 0:
                    raise ValidationError("Set how many shillings to give each day.")
                amount = money(daily * days)
                account = _daily_account(request)
                entry = _give_shillings(
                    customer,
                    when,
                    amount,
                    account,
                    f"Advance · {days} days",
                    days=days,
                    deposit_id=_posted_pot(request),
                )
                messages.success(
                    request,
                    f"Advance {days} × {shillings_text(daily)} = {entry.shilling_label} SLSh. "
                    f"Deducted ${entry.amount} from {entry.account.name}.",
                )
            elif action == "missed":
                when = _entry_date(request.POST.get("entry_date"))
                if customer.daily_entries.filter(
                    kind=CustomerDailyEntry.TAKE, entry_date=when
                ).exists():
                    raise ValidationError("They already took money that day.")
                CustomerDailyEntry.objects.create(
                    customer=customer,
                    kind=CustomerDailyEntry.MISSED,
                    entry_date=when,
                    amount=Decimal("0.00"),
                )
                messages.success(
                    request,
                    f"Marked {when:%d %b %Y} as didn't come. The money stays in the pot.",
                )
            elif action == "undo":
                entry = get_object_or_404(
                    CustomerDailyEntry, pk=request.POST.get("entry"), customer=customer
                )
                if entry.kind == CustomerDailyEntry.DEPOSIT:
                    if entry.payouts.exists():
                        raise ValidationError(
                            "They already took from this deposit, so it stays."
                        )
                    left = money(customer.pill_balance() - entry.amount)
                    if left < 0:
                        raise ValidationError(
                            "They already took that money, so this deposit stays."
                        )
                entry.delete()
                messages.success(request, "Removed that daily entry.")
            else:
                raise ValidationError("Choose a daily take action.")
    except (ValidationError, InvalidOperation, ValueError) as exc:
        messages.error(
            request, _validation_text(exc) if isinstance(exc, ValidationError) else str(exc)
        )
    return redirect("kayd_store:customer_detail", pk=pk)


@require_POST
def customer_lend(request, pk):
    ensure_shop_accounts()
    customer = get_object_or_404(Customer, pk=pk)
    action = (request.POST.get("action") or "add").strip()
    try:
        if action == "undo":
            loan = get_object_or_404(
                CustomerLoan, pk=request.POST.get("loan"), customer=customer
            )
            loan.delete()
            messages.success(request, "Removed that borrowed amount.")
        else:
            when = _entry_date(request.POST.get("entry_date"))
            amount = _posted_amount(request.POST.get("amount"), "the amount he borrowed")
            account = _daily_account(request)
            notes = (request.POST.get("notes") or "").strip()
            CustomerLoan.objects.create(
                customer=customer,
                account=account,
                loan_date=when,
                amount=amount,
                notes=notes,
            )
            messages.success(
                request,
                f"Added ${amount} that {customer.name} borrowed from {account.name}. "
                f"He owes ${customer.current_balance}.",
            )
    except (ValidationError, InvalidOperation, ValueError) as exc:
        messages.error(
            request, _validation_text(exc) if isinstance(exc, ValidationError) else str(exc)
        )
    return redirect("kayd_store:customer_detail", pk=pk)


def customer_pay(request, pk):
    ensure_shop_accounts()
    customer = get_object_or_404(Customer, pk=pk)
    accounts = _shop_accounts()
    payment_date = request.POST.get("payment_date") or date.today().isoformat()
    notes = (request.POST.get("notes") or "").strip()
    error = None
    if request.method == "POST":
        try:
            splits = _split_account_amounts(request, prefix="pay")
            if not splits:
                # Single-account mode: account + amount
                account_id = (request.POST.get("account") or "").strip()
                amount_raw = (request.POST.get("amount") or "").strip()
                if account_id and amount_raw:
                    account = get_object_or_404(Account, pk=account_id, name__in=SHOP_ACCOUNTS)
                    splits = [(account, money(Decimal(amount_raw)))]
            if not splits:
                raise ValidationError("Enter money on Saad, eDahab, or Cash.")
            with transaction.atomic():
                created = {}
                for account, amount in splits:
                    created[account.pk] = CustomerPayment.objects.create(
                        customer=customer,
                        account=account,
                        amount=amount,
                        payment_date=payment_date,
                        notes=notes,
                    )
                _record_mobile_sms(request, splits, payments_by_account=created)
            total = money(sum((amount for _account, amount in splits), Decimal("0")))
            messages.success(
                request,
                f"Saved payment ${total} from {customer.name}.",
            )
            return redirect("kayd_store:customer_detail", pk=customer.pk)
        except (ValidationError, InvalidOperation, ValueError) as exc:
            error = _validation_text(exc) if isinstance(exc, ValidationError) else str(exc)
    return render(
        request,
        "kayd_store/customer_pay.html",
        {
            "customer": customer,
            "accounts": accounts,
            "payment_date": payment_date,
            "notes": notes,
            "balance": customer.current_balance,
            "error": error,
        },
    )


@require_POST
def customer_delete(request, pk):
    customer = get_object_or_404(Customer, pk=pk)
    if (
        customer.sales.exists()
        or customer.payments.exists()
        or customer.loans.exists()
        or customer.daily_entries.exists()
    ):
        messages.error(request, "This customer has sales or payments, so it stays.")
    else:
        customer.delete()
        messages.success(request, "Customer deleted.")
    return redirect("kayd_store:customer_list")


def _quote_products():
    import json

    rows = []
    products = (
        Product.objects.prefetch_related("sale_units", "stock_sizes__cartons")
        .order_by("name")
    )
    for product in products:
        prices = []
        seen = set()

        def add(label, detail, amount):
            amount = money(amount or 0)
            if amount <= 0:
                return
            key = (detail, format(amount, "f"))
            if key in seen:
                return
            seen.add(key)
            prices.append(
                {
                    "label": f"{label} ${trim(amount)}",
                    "detail": detail,
                    "price": format(amount, "f"),
                }
            )

        for unit in product.sale_units.all():
            amount = unit.selling_price or money(
                Decimal(unit.quantity) * Decimal(product.selling_price or 0)
            )
            size = f"{trim(unit.quantity)} {product.stock_unit}"
            add(size, size, amount)
        for size in product.stock_sizes.all():
            if size.selling_price:
                add(size.label, size.label, size.selling_price)
            if size.carton_price and (size.pieces_per_carton or 1) > 1:
                detail = f"{size.label} carton {size.pieces_per_carton}"
                add(detail, detail, size.carton_price)
            for carton in size.cartons.all():
                if carton.price:
                    detail = f"{size.label} × {carton.pieces}"
                    add(detail, detail, carton.price)
        if not prices and product.selling_price:
            add(f"1 {product.stock_unit}", "", product.selling_price)
        title = product.name
        if product.brand:
            title = f"{product.name} · {product.brand}"
        if prices:
            title = f"{title} — {', '.join(row['label'] for row in prices)}"
        rows.append(
            {
                "id": product.pk,
                "title": title,
                "prices_json": json.dumps(prices),
            }
        )
    return rows


def _quotation_sheet_context(quotation):
    shop = get_shop_settings()
    item_count = quotation.items.count()
    return {
        "quotation": quotation,
        "shop_name": shop.shop_name,
        "shop_phone": shop.shop_phone,
        "currency_symbol": shop.currency_symbol,
        "pay_accounts": [a for a in _shop_accounts() if a.phone and a.name != "Cash"],
        "blank_rows": range(max(0, 8 - item_count)),
    }


def _save_quotation(request, quotation=None):
    creating = quotation is None
    if request.method == "POST":
        form = QuotationForm(request.POST, instance=quotation)
        formset = QuotationItemFormSet(
            request.POST, instance=quotation or Quotation()
        )
        if form.is_valid() and formset.is_valid():
            with transaction.atomic():
                saved = form.save()
                formset.instance = saved
                formset.save()
                saved.refresh_total()
            messages.success(request, f"Quotation #{saved.pk} saved.")
            return redirect("kayd_store:quotation_detail", pk=saved.pk)
    else:
        initial = None
        if creating:
            initial = {
                "quote_date": date.today(),
                "valid_until": date.today() + timedelta(days=7),
                "discount": Decimal("0.00"),
            }
        form = QuotationForm(instance=quotation, initial=initial)
        formset = QuotationItemFormSet(instance=quotation or Quotation())
    return render(
        request,
        "kayd_store/quotation_form.html",
        {
            "form": form,
            "formset": formset,
            "products": _quote_products(),
            "creating": creating,
            "quotation": quotation,
        },
    )


def quotation_list(request):
    query = (request.GET.get("q") or "").strip()
    quotations = Quotation.objects.select_related("customer")
    if query:
        filters = (
            models_Q(customer__name__icontains=query)
            | models_Q(customer_name__icontains=query)
            | models_Q(customer__phone__icontains=query)
        )
        if query.isdigit():
            filters = filters | models_Q(pk=int(query))
        quotations = quotations.filter(filters)
    return render(
        request,
        "kayd_store/quotation_list.html",
        {"quotations": quotations, "query": query},
    )


def quotation_create(request):
    if not Product.objects.exists():
        return render(
            request,
            "kayd_store/quotation_form.html",
            {"needs_setup": True, "creating": True},
        )
    return _save_quotation(request)


def quotation_edit(request, pk):
    quotation = get_object_or_404(Quotation, pk=pk)
    return _save_quotation(request, quotation)


def quotation_detail(request, pk):
    quotation = get_object_or_404(
        Quotation.objects.select_related("customer").prefetch_related("items__product"),
        pk=pk,
    )
    return render(
        request,
        "kayd_store/quotation_print.html",
        _quotation_sheet_context(quotation),
    )


@require_POST
def quotation_delete(request, pk):
    quotation = get_object_or_404(Quotation, pk=pk)
    quotation.delete()
    messages.success(request, "Quotation removed.")
    return redirect("kayd_store:quotation_list")


_USER_ACCESS = (
    ("can_pos", "Sales, shift, quotations"),
    ("can_customers", "Customers"),
    ("can_products", "Products"),
    ("can_purchases", "Purchases"),
    ("can_expenses", "Expenses"),
    ("can_inventory", "Inventory"),
    ("can_suppliers", "Suppliers"),
    ("can_accounts", "Accounts"),
    ("can_reports", "Reports"),
    ("can_settings", "Settings"),
)


def _can_manage_users(user):
    if not user.is_authenticated:
        return False
    if user.is_superuser or user.is_staff:
        return True
    profile = get_staff_profile(user)
    return bool(profile and profile.role == StaffProfile.OWNER)


def _is_owner_account(user):
    if user.is_superuser or user.is_staff:
        return True
    profile = StaffProfile.objects.filter(user=user).first()
    return bool(profile and profile.role == StaffProfile.OWNER)


def _user_rows():
    rows = []
    for user in get_user_model().objects.order_by("username"):
        profile = get_staff_profile(user)
        access = [label for field, label in _USER_ACCESS if profile and getattr(profile, field)]
        rows.append(
            {
                "user": user,
                "name": user.get_full_name() or "—",
                "role": profile.get_role_display() if profile else "—",
                "access": ", ".join(access) if access else "None",
                "active": user.is_active,
                "owner": _is_owner_account(user),
            }
        )
    return rows


def _granted_from_post(request):
    return [field for field, _label in _USER_ACCESS if request.POST.get(field)]


def _apply_access(profile, granted):
    for field, _label in _USER_ACCESS:
        setattr(profile, field, field in granted)
    profile.role = StaffProfile.CASHIER
    profile.save()


def _user_form_page(request, person=None):
    if not _can_manage_users(request.user):
        return render(request, "kayd_store/not_allowed.html", status=403)
    owner = bool(person and _is_owner_account(person))
    if person and owner and person.pk != request.user.pk and not request.user.is_superuser:
        messages.error(request, "The owner account stays protected.")
        return redirect("kayd_store:settings_users")
    error = ""
    posted = request.POST if request.method == "POST" else None
    if person and posted is None:
        profile = get_staff_profile(person)
        granted = [field for field, _label in _USER_ACCESS if getattr(profile, field)]
    else:
        granted = _granted_from_post(request) if posted is not None else ["can_pos", "can_customers"]
    if request.method == "POST":
        username = (request.POST.get("username") or "").strip()
        first_name = (request.POST.get("first_name") or "").strip()
        email = (request.POST.get("email") or "").strip()
        password = request.POST.get("password") or ""
        password2 = request.POST.get("password2") or ""
        active = request.POST.get("is_active") == "1"
        User = get_user_model()
        if not username:
            error = "Enter a username."
        elif User.objects.exclude(pk=getattr(person, "pk", None)).filter(username=username).exists():
            error = "That username is already used."
        elif password != password2:
            error = "The two passwords do not match."
        elif not person and not password:
            error = "Enter a password."
        elif password:
            try:
                validate_password(password, person)
            except ValidationError as exc:
                error = " ".join(exc.messages)
        if owner and not active:
            others = User.objects.filter(is_active=True, is_staff=True).exclude(pk=person.pk)
            if not others.exists() and not User.objects.filter(is_active=True, is_superuser=True).exclude(pk=person.pk).exists():
                error = "The owner account has to stay active."
        if not error:
            if person is None:
                person = User.objects.create_user(username=username, password=password, email=email)
            else:
                person.username = username
                person.email = email
                if password:
                    person.set_password(password)
            person.first_name = first_name
            person.is_active = active
            if not owner:
                person.is_staff = False
                person.is_superuser = False
            person.save()
            if not owner:
                _apply_access(get_staff_profile(person), granted)
            messages.success(request, f"Saved {person.username}.")
            return redirect("kayd_store:settings_users")
    return render(
        request,
        "kayd_store/settings_user_form.html",
        {
            "person": person,
            "owner_account": owner,
            "access": _USER_ACCESS,
            "granted": granted,
            "error": error,
            "username": (posted.get("username") if posted else (person.username if person else "")) or "",
            "first_name": (posted.get("first_name") if posted else (person.first_name if person else "")) or "",
            "email": (posted.get("email") if posted else (person.email if person else "")) or "",
            "is_active": (posted.get("is_active") == "1") if posted else (person.is_active if person else True),
        },
    )


def settings_users(request):
    if not _can_manage_users(request.user):
        return render(request, "kayd_store/not_allowed.html", status=403)
    return render(request, "kayd_store/settings_users.html", {"rows": _user_rows()})


def settings_user_add(request):
    return _user_form_page(request)


def settings_user_edit(request, pk):
    person = get_object_or_404(get_user_model(), pk=pk)
    return _user_form_page(request, person)


@require_POST
def settings_user_delete(request, pk):
    if not _can_manage_users(request.user):
        return render(request, "kayd_store/not_allowed.html", status=403)
    person = get_object_or_404(get_user_model(), pk=pk)
    if person.pk == request.user.pk:
        messages.error(request, "You cannot delete the account you are using.")
    elif _is_owner_account(person):
        messages.error(request, "The owner account stays protected.")
    else:
        username = person.username
        person.delete()
        messages.success(request, f"Deleted {username}.")
    return redirect("kayd_store:settings_users")


def settings_home(request):
    ensure_shop_accounts()
    accounts = _shop_accounts()
    shop = get_shop_settings()
    form = PaymentAccountsForm(
        request.POST or None, accounts=accounts, shop=shop
    )
    if request.method == "POST" and form.is_valid():
        form.save()
        messages.success(request, "Shop and payment numbers saved.")
        return redirect("kayd_store:settings")
    return render(
        request,
        "kayd_store/settings.html",
        {
            "accounts": accounts,
            "payment_form": form,
            "counts": {
                "products": Product.objects.count(),
                "customers": Customer.objects.count(),
                "suppliers": Supplier.objects.count(),
                "expenses": Expense.objects.count(),
            },
        },
    )


_IMPORT_LABELS = {
    "customers": "Customers",
    "suppliers": "Suppliers",
    "products": "Products",
}


def settings_sample(request, kind):
    if kind not in KINDS:
        raise Http404
    payload = sample_bytes(kind)
    response = HttpResponse(
        payload,
        content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )
    response["Content-Disposition"] = f'attachment; filename="kayd-{kind}-sample.xlsx"'
    return response


@require_POST
def settings_import(request, kind):
    if kind not in KINDS:
        raise Http404
    upload = request.FILES.get("file")
    label = _IMPORT_LABELS[kind]
    if upload is None:
        messages.error(request, f"Choose the {label.lower()} Excel file first.")
        return redirect("kayd_store:settings")
    if not upload.name.lower().endswith(".xlsx"):
        messages.error(request, "Use an Excel file that ends in .xlsx. Download the sample and fill that.")
        return redirect("kayd_store:settings")
    try:
        result = import_workbook(kind, upload)
    except ValueError as exc:
        messages.error(request, str(exc))
        return redirect("kayd_store:settings")
    parts = [f"{label}: added {result.created}."]
    if result.skipped:
        parts.append(f"Skipped {result.skipped} already in the shop.")
    if result.errors:
        parts.append(" ".join(result.errors[:8]))
        if result.created:
            messages.warning(request, " ".join(parts))
        else:
            messages.error(request, " ".join(parts))
    else:
        messages.success(request, " ".join(parts))
    return redirect("kayd_store:settings")
