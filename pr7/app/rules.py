import json
import re
from dataclasses import dataclass
from datetime import date
from decimal import Decimal, InvalidOperation
from functools import lru_cache
from pathlib import Path

REFERENCE_DIR = Path(__file__).resolve().parent.parent / "reference"
VAT_RATE = Decimal("0.20")
CENT = Decimal("0.01")
REQUIRED = ["number", "date", "supplier.name", "supplier.code", "supplier.iban", "buyer.name", "buyer.code", "total"]


@dataclass
class Issue:
    field: str
    rule: str
    message: str
    severity: str = "error"


@lru_cache(maxsize=1)
def load_reference() -> tuple[dict, list[dict]]:
    company = json.loads((REFERENCE_DIR / "company.json").read_text(encoding="utf-8"))
    suppliers = json.loads((REFERENCE_DIR / "suppliers.json").read_text(encoding="utf-8"))
    return company, suppliers


def get(document: dict, path: str):
    value = document
    for part in path.split("."):
        if not isinstance(value, dict):
            return None
        value = value.get(part)
    return value


def money(value) -> Decimal | None:
    if value in (None, ""):
        return None
    try:
        return Decimal(str(value).replace(" ", "").replace(",", ".")).quantize(CENT)
    except InvalidOperation:
        return None


def normalize_name(name: str | None) -> str:
    if not name:
        return ""
    name = name.lower().replace("'", "ʼ").replace("’", "ʼ").replace("`", "ʼ")
    return re.sub(r"[«»\"\s]+", " ", name).strip()


def iban_valid(iban: str) -> bool:
    if not re.fullmatch(r"[A-Z]{2}\d{2}[A-Z0-9]{10,30}", iban):
        return False
    rearranged = iban[4:] + iban[:4]
    digits = "".join(str(int(ch, 36)) for ch in rearranged)
    return int(digits) % 97 == 1


def edrpou_valid(code: str) -> bool:
    if not re.fullmatch(r"\d{8}", code):
        return False
    digits = [int(c) for c in code]
    value = int(code)
    weights = [7, 1, 2, 3, 4, 5, 6] if 30000000 < value < 60000000 else [1, 2, 3, 4, 5, 6, 7]
    check = sum(d * w for d, w in zip(digits, weights)) % 11
    if check == 10:
        weights = [w + 2 for w in weights]
        check = sum(d * w for d, w in zip(digits, weights)) % 11
        if check == 10:
            check = 0
    return check == digits[7]


def rnokpp_valid(code: str) -> bool:
    if not re.fullmatch(r"\d{10}", code):
        return False
    digits = [int(c) for c in code]
    weights = [-1, 5, 7, 9, 4, 6, 10, 5, 7]
    return sum(d * w for d, w in zip(digits, weights)) % 11 % 10 == digits[9]


def code_valid(code: str) -> bool:
    return edrpou_valid(code) if len(code) == 8 else rnokpp_valid(code)


def parse_date(value):
    try:
        return date.fromisoformat(value)
    except (TypeError, ValueError):
        return None


def check_required(document: dict) -> list[Issue]:
    issues = [Issue(path, "missing_required", "обов'язкове поле відсутнє або не прочитане")
              for path in REQUIRED if get(document, path) in (None, "")]
    if not document.get("items"):
        issues.append(Issue("items", "missing_required", "у документі не знайдено жодної позиції"))
    return issues


def check_codes(document: dict) -> list[Issue]:
    issues = []
    iban = get(document, "supplier.iban")
    if iban and not iban_valid(iban):
        issues.append(Issue("supplier.iban", "iban_checksum",
                            f"IBAN {iban} не проходить перевірку контрольного числа (mod 97)"))
    for path in ("supplier.code", "buyer.code"):
        code = get(document, path)
        if code and not code_valid(code):
            kind = "ЄДРПОУ" if len(code) == 8 else "РНОКПП"
            issues.append(Issue(path, "code_checksum", f"код {code} не проходить перевірку контрольного розряду {kind}"))
    return issues


def check_arithmetic(document: dict) -> list[Issue]:
    issues = []
    items = document.get("items") or []
    amounts = []
    for n, item in enumerate(items):
        quantity, price, amount = money(item.get("quantity")), money(item.get("price")), money(item.get("amount"))
        if quantity is None or price is None or amount is None:
            issues.append(Issue(f"items.{n}.amount", "item_incomplete", f"у рядку {n + 1} не прочитано кількість, ціну або суму"))
            amounts.append(amount)
            continue
        expected = (quantity * price).quantize(CENT)
        if expected != amount:
            issues.append(Issue(f"items.{n}.amount", "arithmetic_line",
                                f"рядок {n + 1}: {quantity} x {price} = {expected}, а в документі {amount}"))
        amounts.append(amount)

    net, vat, total = money(document.get("total_without_vat")), money(document.get("vat")), money(document.get("total"))
    if items and all(a is not None for a in amounts):
        items_sum = sum(amounts, Decimal("0.00"))
        base = net if net is not None else (total if vat is None else None)
        if base is not None and base != items_sum:
            field = "total_without_vat" if net is not None else "total"
            issues.append(Issue(field, "arithmetic_total", f"сума позицій {items_sum}, а в документі {base}"))
    if net is not None and vat is not None and vat != 0:
        expected_vat = (net * VAT_RATE).quantize(CENT)
        if expected_vat != vat:
            issues.append(Issue("vat", "arithmetic_vat", f"20% від {net} = {expected_vat}, а в документі {vat}"))
    if total is not None and net is not None:
        expected_total = net + (vat or Decimal("0.00"))
        if expected_total != total:
            issues.append(Issue("total", "arithmetic_total", f"{net} + ПДВ {vat or 0} = {expected_total}, а в документі {total}"))
    return issues


def check_dates(document: dict) -> list[Issue]:
    issues = []
    issued = parse_date(document.get("date"))
    valid_until = parse_date(document.get("valid_until"))
    if document.get("date") and issued is None:
        issues.append(Issue("date", "date_invalid", f"дата {document.get('date')} не існує"))
    if document.get("valid_until") and valid_until is None:
        issues.append(Issue("valid_until", "date_invalid", f"дата {document.get('valid_until')} не існує"))
    if issued and issued > date.today():
        issues.append(Issue("date", "date_future", f"рахунок датовано майбутнім числом {issued}"))
    if issued and valid_until and valid_until < issued:
        issues.append(Issue("valid_until", "date_order", "строк дії раніше за дату рахунку"))
    return issues


def check_buyer(document: dict) -> list[Issue]:
    company, _ = load_reference()
    issues = []
    name, code = get(document, "buyer.name"), get(document, "buyer.code")
    if name and normalize_name(name) != normalize_name(company["name"]):
        issues.append(Issue("buyer.name", "buyer", f"покупець «{name}», а не «{company['name']}»"))
    if code and code != company["code"]:
        issues.append(Issue("buyer.code", "buyer", f"код покупця {code}, а в нашої компанії {company['code']}"))
    return issues


def check_supplier(document: dict) -> list[Issue]:
    _, suppliers = load_reference()
    code, iban = get(document, "supplier.code"), get(document, "supplier.iban")
    if not code:
        return []
    known = next((s for s in suppliers if s["code"] == code), None)
    if known is None:
        return [Issue("supplier.code", "supplier_registry", f"постачальника з кодом {code} немає в довіднику")]
    issues = []
    if iban and iban != known["iban"]:
        issues.append(Issue("supplier.iban", "iban_registry",
                            f"IBAN не збігається з довідником ({known['iban']}); зміну реквізитів треба підтвердити з постачальником"))
    if not known["vat_payer"] and money(document.get("vat")):
        issues.append(Issue("vat", "vat_payer", "постачальник не платник ПДВ, а в документі є ПДВ"))
    if known["vat_payer"] and document.get("vat") is None and document.get("total") is not None:
        issues.append(Issue("vat", "vat_payer", "постачальник платник ПДВ, а ПДВ у документі не знайдено", "warning"))
    return issues


def check(document: dict) -> list[Issue]:
    if document.get("document_type") != "рахунок":
        return [Issue("document_type", "document_type", "документ не є рахунком на оплату")]
    issues = []
    for rule in (check_required, check_codes, check_arithmetic, check_dates, check_buyer, check_supplier):
        issues.extend(rule(document))
    return issues
