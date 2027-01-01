"""Tests for square_payment_doctor."""

import csv
import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timezone
from decimal import Decimal, ROUND_HALF_UP

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import square_payment_doctor as doctor

AS_OF = datetime(2026, 12, 23, tzinfo=timezone.utc)
EXAMPLES = os.path.join(os.path.dirname(__file__), "..", "examples")

HEADERS = [
    "Date", "Time", "Time Zone", "Category", "Item", "Qty",
    "Gross Sales", "Discounts", "Net Sales", "Tax", "Tip",
    "Total Collected", "Source", "Card Brand", "Fees",
    "Net Total", "Location", "Dining Option", "Payment ID",
    "Transaction ID", "Event Type", "Deposit ID",
    "Deposit Date",
]

CURRENCY_HEADERS = ["Currency"] + HEADERS


def _q(value):
    return value.quantize(Decimal("0.01"),
                          rounding=ROUND_HALF_UP)


def make_row(**overrides):
    row = {header: "" for header in HEADERS}
    gross = Decimal(overrides.get("Gross Sales", "20.00"))
    discounts = Decimal(overrides.get("Discounts", "0.00"))
    net = gross + discounts
    tax = _q(net * Decimal("0.08"))
    tip = Decimal(overrides.get("Tip", "3.00"))
    total = net + tax + tip
    source = overrides.get("Source", "Card")
    event = overrides.get("Event Type", "Payment")
    if source == "Cash":
        fees = Decimal("0.00")
    else:
        fees = -_q(abs(total) * Decimal("0.026")
                   + Decimal("0.10"))
        if event == "Refund":
            fees = -fees
    row.update({
        "Date": "12/05/2026", "Time": "10:00:00",
        "Time Zone": "CST", "Category": "Food",
        "Item": "Sandwich", "Qty": "1",
        "Gross Sales": str(gross),
        "Discounts": str(discounts),
        "Net Sales": str(net), "Tax": str(tax),
        "Tip": str(tip), "Total Collected": str(total),
        "Source": source,
        "Card Brand": "Visa" if source != "Cash" else "",
        "Fees": str(fees), "Net Total": str(total + fees),
        "Location": "Downtown", "Dining Option": "Dine In",
        "Payment ID": "PAY1", "Transaction ID": "TXN-PAY1",
        "Event Type": event, "Deposit ID": "DEP-1",
        "Deposit Date": "12/07/2026",
    })
    row.update(overrides)
    return row


def sale(pay="PAY1", gross="20.00", date="12/05/2026",
         time="10:00:00", **extra):
    params = {"Gross Sales": gross, "Date": date,
              "Time": time, "Payment ID": pay,
              "Transaction ID": "TXN-" + pay}
    params.update(extra)
    row = make_row(**params)
    row.update(extra)
    return row


def refund(pay="PAYR1", gross="-20.00", date="12/08/2026",
           **extra):
    params = {"Gross Sales": gross, "Tip": "-3.00",
              "Date": date, "Payment ID": pay,
              "Transaction ID": "TXN-" + pay,
              "Event Type": "Refund",
              "Deposit Date": "12/09/2026"}
    params.update(extra)
    row = make_row(**params)
    row.update(extra)
    return row


def make_text(rows, headers=None, delimiter=","):
    headers = headers or HEADERS
    buffer = io.StringIO()
    writer = csv.writer(buffer, delimiter=delimiter,
                        lineterminator="\n")
    writer.writerow(headers)
    for row in rows:
        writer.writerow([row.get(header, "")
                         for header in headers])
    return buffer.getvalue()


def make_currency_text(rows):
    return make_text(rows, headers=CURRENCY_HEADERS)


def audit_text(text, **opt_overrides):
    opts = doctor.default_opts()
    opts.update(opt_overrides)
    rows, findings = doctor.parse_transactions_text(text, AS_OF)
    findings.extend(doctor.audit(rows, AS_OF, opts))
    summary = doctor.summarize(rows, findings)
    return rows, findings, summary


def audit_rows(rows, **opt_overrides):
    return audit_text(make_text(rows), **opt_overrides)


def codes(findings):
    return [item.code for item in findings]


class MoneyTests(unittest.TestCase):
    def test_plain(self):
        self.assertEqual(doctor.parse_money("12.34"),
                         (Decimal("12.34"), True))

    def test_negative(self):
        self.assertEqual(doctor.parse_money("-12.34")[0],
                         Decimal("-12.34"))

    def test_thousands_commas(self):
        self.assertEqual(doctor.parse_money("1,234.56")[0],
                         Decimal("1234.56"))

    def test_currency_symbol_prefix(self):
        self.assertEqual(doctor.parse_money("$12.34")[0],
                         Decimal("12.34"))

    def test_currency_symbol_negative(self):
        self.assertEqual(doctor.parse_money("-$12.34")[0],
                         Decimal("-12.34"))

    def test_currency_code_prefix(self):
        self.assertEqual(doctor.parse_money("USD 12.34")[0],
                         Decimal("12.34"))

    def test_currency_code_suffix(self):
        self.assertEqual(doctor.parse_money("12.34 USD")[0],
                         Decimal("12.34"))

    def test_accounting_parentheses(self):
        self.assertEqual(doctor.parse_money("(12.34)")[0],
                         Decimal("-12.34"))

    def test_trailing_minus(self):
        self.assertEqual(doctor.parse_money("12.34-")[0],
                         Decimal("-12.34"))

    def test_decimal_comma(self):
        self.assertEqual(doctor.parse_money("12,34")[0],
                         Decimal("12.34"))

    def test_european_thousands(self):
        self.assertEqual(doctor.parse_money("1.234,56")[0],
                         Decimal("1234.56"))

    def test_empty_is_missing_not_invalid(self):
        self.assertEqual(doctor.parse_money(""), (None, True))

    def test_invalid_text(self):
        self.assertEqual(doctor.parse_money("abc"),
                         (None, False))

    def test_nan_is_invalid(self):
        self.assertFalse(doctor.parse_money("NaN")[1])

    def test_infinity_is_invalid(self):
        self.assertFalse(doctor.parse_money("Infinity")[1])

    def test_qty_decimal(self):
        self.assertEqual(doctor.parse_qty("1.5"),
                         (Decimal("1.5"), True))

    def test_qty_invalid(self):
        self.assertEqual(doctor.parse_qty("two"),
                         (None, False))

    def test_money_text(self):
        self.assertEqual(
            doctor.money_text(Decimal("12.3")), "12.30")
        self.assertEqual(doctor.money_text(None), "-")


class DateTests(unittest.TestCase):
    def test_iso_date(self):
        parsed = doctor.parse_timestamp("2026-12-05")
        self.assertEqual(parsed.strftime("%Y-%m-%d"),
                         "2026-12-05")

    def test_us_slash_date_month_first(self):
        parsed = doctor.parse_timestamp("12/05/2026")
        self.assertEqual((parsed.month, parsed.day), (12, 5))

    def test_date_and_time_columns_combine(self):
        parsed, ok = doctor.parse_date_time(
            "12/05/2026", "10:30:00")
        self.assertTrue(ok)
        self.assertEqual((parsed.hour, parsed.minute),
                         (10, 30))

    def test_twelve_hour_time(self):
        parsed, ok = doctor.parse_date_time(
            "12/05/2026", "2:30 PM")
        self.assertTrue(ok)
        self.assertEqual(parsed.hour, 14)

    def test_zone_abbreviation_dropped(self):
        parsed = doctor.parse_timestamp("12/05/2026 CST")
        self.assertIsNotNone(parsed)

    def test_invalid_date(self):
        self.assertIsNone(doctor.parse_timestamp("not a date"))

    def test_empty_date(self):
        self.assertEqual(doctor.parse_date_time("", ""),
                         (None, True))

    def test_invalid_date_not_ok(self):
        self.assertEqual(
            doctor.parse_date_time("garbage", ""), (None, False))

    def test_future_date_flagged(self):
        _, findings, _ = audit_rows(
            [sale(date="12/28/2026",
                  **{"Deposit Date": "12/29/2026"})])
        self.assertIn("future-date", codes(findings))

    def test_as_of_day_not_future(self):
        _, findings, _ = audit_rows(
            [sale(date="12/23/2026",
                  **{"Deposit Date": "12/24/2026"})])
        self.assertNotIn("future-date", codes(findings))


class ParseTests(unittest.TestCase):
    def test_snake_case_headers(self):
        headers = [h.lower().replace(" ", "_")
                   for h in HEADERS]
        row = {key.lower().replace(" ", "_"): value
               for key, value in sale().items()}
        rows, findings, _ = audit_text(
            make_text([row], headers=headers))
        self.assertEqual(len(rows), 1)
        self.assertEqual(findings, [])

    def test_alias_headers(self):
        headers = ["Transaction Date", "Quantity", "Gross",
                   "Discount", "Net Sales", "Sales Tax",
                   "Tips", "Total", "Tender", "Fee", "Net",
                   "Store", "Payment ID", "Event",
                   "Payout ID", "Payout Date"]
        row = sale()
        alias_row = {
            "Transaction Date": row["Date"],
            "Quantity": "1", "Gross": row["Gross Sales"],
            "Discount": "0.00",
            "Net Sales": row["Net Sales"],
            "Sales Tax": row["Tax"], "Tips": row["Tip"],
            "Total": row["Total Collected"],
            "Tender": "Card", "Fee": row["Fees"],
            "Net": row["Net Total"], "Store": "Downtown",
            "Payment ID": "PAY1", "Event": "Payment",
            "Payout ID": "DEP-1",
            "Payout Date": "12/07/2026",
        }
        rows, findings, _ = audit_text(
            make_text([alias_row], headers=headers))
        self.assertEqual(len(rows), 1)
        self.assertEqual(findings, [])

    def test_tab_delimiter(self):
        rows, _, _ = audit_text(
            make_text([sale()], delimiter="\t"))
        self.assertEqual(len(rows), 1)

    def test_semicolon_delimiter(self):
        rows, _, _ = audit_text(
            make_text([sale()], delimiter=";"))
        self.assertEqual(len(rows), 1)

    def test_pipe_delimiter(self):
        rows, _, _ = audit_text(
            make_text([sale()], delimiter="|"))
        self.assertEqual(len(rows), 1)

    def test_bom_header(self):
        rows, _, _ = audit_text("\ufeff" + make_text([sale()]))
        self.assertEqual(len(rows), 1)

    def test_extra_columns_ignored(self):
        headers = HEADERS + ["Customer Note"]
        row = sale()
        row["Customer Note"] = "extra"
        rows, findings, _ = audit_text(
            make_text([row], headers=headers))
        self.assertEqual(len(rows), 1)
        self.assertEqual(findings, [])

    def test_missing_gross_column_rejected(self):
        with self.assertRaises(ValueError):
            audit_text("Date,Item\n12/05/2026,Soup\n")

    def test_gross_alone_rejected(self):
        with self.assertRaises(ValueError):
            audit_text("Gross Sales\n20.00\n")

    def test_empty_file_rejected(self):
        with self.assertRaises(ValueError):
            audit_text("")

    def test_missing_columns_warn_with_aliases(self):
        text = ("Date,Gross Sales,Payment ID\n"
                "12/05/2026,20.00,PAY1\n")
        _, findings, _ = audit_text(text)
        missing = [f for f in findings
                   if f.code == "missing-column"]
        self.assertGreaterEqual(len(missing), 4)
        self.assertTrue(any("aliases tried" in f.message
                            for f in missing))

    def test_missing_id_columns_warn(self):
        headers = [h for h in HEADERS
                   if h not in ("Payment ID",
                                "Transaction ID")]
        _, findings, _ = audit_text(
            make_text([sale()], headers=headers))
        self.assertIn("missing-column", codes(findings))

    def test_malformed_row_reported_and_skipped(self):
        text = make_text([sale()]) + "12/06/2026,extra\n"
        rows, findings, _ = audit_text(text)
        self.assertEqual(len(rows), 1)
        self.assertIn("malformed-row", codes(findings))

    def test_blank_rows_skipped(self):
        rows, findings, _ = audit_text(
            make_text([sale()]) + "\n\n")
        self.assertEqual(len(rows), 1)
        self.assertEqual(findings, [])

    def test_money_with_symbols_in_file(self):
        row = sale()
        row["Gross Sales"] = "$20.00"
        row["Fees"] = "-$0.76"
        _, findings, _ = audit_rows([row])
        self.assertNotIn("invalid-amount", codes(findings))

    def test_quoted_item_with_comma(self):
        rows, _, _ = audit_rows(
            [sale(**{"Item": "Soup, Large"})])
        self.assertEqual(rows[0]["item"], "Soup, Large")


class MathTests(unittest.TestCase):
    def test_mixed_currencies_are_reported_and_summed_separately(self):
        usd = sale(pay="USD1")
        usd["Currency"] = "USD"
        cad = sale(pay="CAD1", gross="30.00")
        cad["Currency"] = "CAD"
        _, findings, summary = audit_text(make_currency_text([usd, cad]))

        mixed = [item for item in findings if item.code == "mixed-currency"]
        self.assertEqual(len(mixed), 1)
        self.assertIn("CAD x1", mixed[0].message)
        self.assertIn("USD x1", mixed[0].message)
        self.assertEqual(summary["per_currency"]["USD"]["rows"], 1)
        self.assertEqual(summary["per_currency"]["CAD"]["rows"], 1)
        self.assertEqual(summary["per_currency"]["USD"]["gross_sales"], "20.00")
        self.assertEqual(summary["per_currency"]["CAD"]["gross_sales"], "30.00")

    def test_currency_column_adds_per_currency_json_block(self):
        row = sale()
        row["Currency"] = "USD"
        _, _, summary = audit_text(make_currency_text([row]))
        self.assertEqual(summary["per_currency"]["USD"]["net_total"], row["Net Total"])

    def test_missing_currency_column_has_no_per_currency_block(self):
        _, _, summary = audit_rows([sale()])
        self.assertNotIn("per_currency", summary)

    def test_clean_sale_quiet(self):
        _, findings, _ = audit_rows([sale()])
        self.assertEqual(findings, [])

    def test_discount_math_quiet(self):
        _, findings, _ = audit_rows(
            [sale(**{"Discounts": "-2.00"})])
        self.assertEqual(findings, [])

    def test_net_sales_mismatch(self):
        row = sale(**{"Discounts": "-5.00"})
        row["Net Sales"] = "10.00"
        row["Tax"] = "0.80"
        row["Total Collected"] = "13.80"
        row["Fees"] = "-0.46"
        row["Net Total"] = "13.34"
        _, findings, _ = audit_rows([row])
        self.assertIn("net-sales-mismatch", codes(findings))

    def test_total_collected_mismatch(self):
        row = sale()
        row["Total Collected"] = "30.00"
        row["Fees"] = "-0.88"
        row["Net Total"] = "29.12"
        _, findings, _ = audit_rows([row])
        self.assertIn("total-collected-mismatch",
                      codes(findings))

    def test_net_total_mismatch(self):
        row = sale()
        row["Net Total"] = "30.00"
        _, findings, _ = audit_rows([row])
        self.assertIn("net-total-mismatch", codes(findings))

    def test_within_tolerance_quiet(self):
        row = sale()
        row["Net Total"] = str(
            Decimal(row["Net Total"]) + Decimal("0.01"))
        _, findings, _ = audit_rows([row])
        self.assertNotIn("net-total-mismatch", codes(findings))

    def test_beyond_tolerance_flagged(self):
        row = sale()
        row["Net Total"] = str(
            Decimal(row["Net Total"]) + Decimal("0.02"))
        _, findings, _ = audit_rows([row])
        self.assertIn("net-total-mismatch", codes(findings))

    def test_wider_tolerance_quiet(self):
        row = sale()
        row["Net Total"] = str(
            Decimal(row["Net Total"]) + Decimal("0.04"))
        _, findings, _ = audit_rows(
            [row], tolerance=Decimal("0.05"))
        self.assertNotIn("net-total-mismatch", codes(findings))

    def test_blank_discount_tax_tip_read_zero(self):
        row = sale(**{"Tip": "0.00"})
        row["Discounts"] = ""
        row["Tax"] = ""
        row["Tip"] = ""
        row["Total Collected"] = row["Net Sales"]
        total = Decimal(row["Total Collected"])
        fees = -_q(total * Decimal("0.026")
                   + Decimal("0.10"))
        row["Fees"] = str(fees)
        row["Net Total"] = str(total + fees)
        _, findings, _ = audit_rows([row])
        self.assertEqual(findings, [])

    def test_invalid_amount_error(self):
        row = sale()
        row["Gross Sales"] = "not-a-number"
        _, findings, _ = audit_rows([row])
        self.assertIn("invalid-amount", codes(findings))

    def test_missing_gross_error(self):
        row = sale()
        row["Gross Sales"] = ""
        _, findings, _ = audit_rows([row])
        self.assertIn("missing-amount", codes(findings))

    def test_missing_net_sales_error(self):
        row = sale()
        row["Net Sales"] = ""
        _, findings, _ = audit_rows([row])
        self.assertIn("missing-amount", codes(findings))

    def test_missing_total_error(self):
        row = sale()
        row["Total Collected"] = ""
        _, findings, _ = audit_rows([row])
        self.assertIn("missing-amount", codes(findings))

    def test_missing_net_total_error(self):
        row = sale()
        row["Net Total"] = ""
        _, findings, _ = audit_rows([row])
        self.assertIn("missing-amount", codes(findings))

    def test_refund_math_quiet(self):
        _, findings, _ = audit_rows([sale(), refund()])
        self.assertEqual(findings, [])

    def test_mismatch_message_shows_difference(self):
        row = sale()
        row["Net Total"] = "30.00"
        _, findings, _ = audit_rows([row])
        message = [f.message for f in findings
                   if f.code == "net-total-mismatch"][0]
        self.assertIn("difference of", message)


class SignAndQtyTests(unittest.TestCase):
    def test_positive_fee_error(self):
        row = sale()
        total = Decimal(row["Total Collected"])
        row["Fees"] = "0.74"
        row["Net Total"] = str(total + Decimal("0.74"))
        _, findings, _ = audit_rows([row])
        self.assertIn("positive-fee", codes(findings))

    def test_refund_positive_fee_quiet(self):
        _, findings, _ = audit_rows([sale(), refund()])
        self.assertNotIn("positive-fee", codes(findings))

    def test_positive_discount_warns(self):
        _, findings, _ = audit_rows(
            [sale(**{"Discounts": "2.00"})])
        self.assertIn("positive-discount", codes(findings))

    def test_negative_tax_warns(self):
        row = sale()
        row["Tax"] = "-1.60"
        row["Total Collected"] = "21.40"
        row["Fees"] = "-0.66"
        row["Net Total"] = "20.74"
        _, findings, _ = audit_rows([row])
        self.assertIn("negative-tax", codes(findings))

    def test_negative_tip_warns(self):
        row = sale()
        row["Tip"] = "-1.00"
        row["Total Collected"] = "20.60"
        row["Fees"] = "-0.64"
        row["Net Total"] = "19.96"
        _, findings, _ = audit_rows([row])
        self.assertIn("negative-tip", codes(findings))

    def test_negative_gross_not_refund(self):
        row = make_row(**{"Gross Sales": "-15.00",
                          "Tip": "0.00", "Fees": "0.52"})
        _, findings, _ = audit_rows([row])
        self.assertIn("negative-gross-not-refund",
                      codes(findings))

    def test_refund_positive_gross_warns(self):
        row = refund(gross="20.00")
        _, findings, _ = audit_rows([sale(), row])
        self.assertIn("refund-positive-gross",
                      codes(findings))

    def test_zero_qty_error(self):
        _, findings, _ = audit_rows([sale(**{"Qty": "0"})])
        self.assertIn("invalid-qty", codes(findings))

    def test_negative_qty_error(self):
        _, findings, _ = audit_rows([sale(**{"Qty": "-1"})])
        self.assertIn("invalid-qty", codes(findings))

    def test_fractional_qty_quiet(self):
        _, findings, _ = audit_rows([sale(**{"Qty": "1.5"})])
        self.assertEqual(findings, [])

    def test_missing_qty_warns(self):
        _, findings, _ = audit_rows([sale(**{"Qty": ""})])
        self.assertIn("missing-qty", codes(findings))

    def test_unreadable_qty_error(self):
        _, findings, _ = audit_rows([sale(**{"Qty": "two"})])
        self.assertIn("invalid-qty", codes(findings))

    def test_discounts_exceed_gross_warns(self):
        row = make_row(**{"Gross Sales": "20.00",
                          "Discounts": "-25.00",
                          "Tip": "0.00"})
        _, findings, _ = audit_rows([row])
        self.assertIn("negative-net-sales", codes(findings))

    def test_zero_amount_row_warns(self):
        row = make_row(**{"Gross Sales": "0.00",
                          "Tip": "0.00", "Source": "Cash"})
        _, findings, _ = audit_rows([row])
        self.assertIn("zero-amount-row", codes(findings))


class DuplicateTests(unittest.TestCase):
    def test_duplicate_payment_id(self):
        rows = [sale(pay="PAY1"),
                sale(pay="PAY1", gross="30.00",
                     time="11:00:00",
                     **{"Transaction ID": "TXN-OTHER"})]
        _, findings, _ = audit_rows(rows)
        self.assertIn("duplicate-payment-id", codes(findings))

    def test_duplicate_transaction_id(self):
        rows = [sale(pay="PAY1"),
                sale(pay="PAY2", gross="30.00",
                     time="11:00:00",
                     **{"Transaction ID": "TXN-PAY1"})]
        _, findings, _ = audit_rows(rows)
        self.assertIn("duplicate-transaction-id",
                      codes(findings))

    def test_exact_duplicate_different_id(self):
        rows = [sale(pay="PAY1"), sale(pay="PAY2")]
        _, findings, _ = audit_rows(rows)
        self.assertIn("duplicate-row", codes(findings))

    def test_same_amount_different_time_not_exact(self):
        rows = [sale(pay="PAY1"),
                sale(pay="PAY2", time="11:00:00")]
        _, findings, _ = audit_rows(rows)
        self.assertNotIn("duplicate-row", codes(findings))

    def test_same_id_exact_row_not_double_flagged(self):
        rows = [sale(pay="PAY1"), sale(pay="PAY1")]
        _, findings, _ = audit_rows(rows)
        self.assertNotIn("duplicate-row", codes(findings))
        self.assertIn("duplicate-payment-id", codes(findings))

    def test_missing_payment_id_money_row_error(self):
        row = sale()
        row["Payment ID"] = ""
        row["Transaction ID"] = ""
        _, findings, _ = audit_rows([row])
        found = [f for f in findings
                 if f.code == "missing-payment-id"]
        self.assertEqual(found[0].severity, "error")

    def test_missing_payment_id_zero_row_warning(self):
        row = make_row(**{"Gross Sales": "0.00",
                          "Tip": "0.00", "Source": "Cash",
                          "Payment ID": "",
                          "Transaction ID": ""})
        _, findings, _ = audit_rows([row])
        found = [f for f in findings
                 if f.code == "missing-payment-id"]
        self.assertEqual(found[0].severity, "warning")

    def test_unique_ids_quiet(self):
        rows = [sale(pay="PAY%d" % n, gross=str(10 + n),
                     time="1%d:00:00" % n)
                for n in range(1, 5)]
        _, findings, _ = audit_rows(rows)
        self.assertEqual(findings, [])


class RefundTests(unittest.TestCase):
    def test_full_refund_quiet(self):
        _, findings, _ = audit_rows([sale(), refund()])
        self.assertNotIn("refund-no-original",
                         codes(findings))

    def test_refund_no_original_warns(self):
        _, findings, _ = audit_rows(
            [sale(), refund(gross="-77.77")])
        self.assertIn("refund-no-original", codes(findings))

    def test_refund_matching_total_quiet(self):
        row = refund(gross="-24.60")
        row["Tax"] = "0.00"
        row["Tip"] = "0.00"
        row["Net Sales"] = "-24.60"
        row["Total Collected"] = "-24.60"
        row["Fees"] = "0.74"
        row["Net Total"] = "-23.86"
        _, findings, _ = audit_rows([sale(), row])
        self.assertNotIn("refund-no-original",
                         codes(findings))

    def test_partial_refund_no_match_warns(self):
        _, findings, _ = audit_rows(
            [sale(), refund(gross="-5.00")])
        self.assertIn("refund-no-original", codes(findings))

    def test_refund_detected_by_category(self):
        row = refund(gross="-77.77")
        row["Event Type"] = "Payment"
        row["Category"] = "Refund"
        _, findings, _ = audit_rows([sale(), row])
        self.assertIn("refund-no-original", codes(findings))
        self.assertNotIn("negative-gross-not-refund",
                         codes(findings))


class FeeTests(unittest.TestCase):
    def _rated_sales(self, high_fee=None):
        rows = []
        for n in range(1, 7):
            rows.append(sale(pay="PAY%d" % n,
                             gross=str(15 + 5 * n),
                             time="1%d:00:00" % n))
        if high_fee is not None:
            row = sale(pay="PAY99", gross="40.00",
                       time="19:00:00")
            total = Decimal(row["Total Collected"])
            row["Fees"] = high_fee
            row["Net Total"] = str(total
                                   + Decimal(high_fee))
            rows.append(row)
        return rows

    def test_normal_fees_quiet(self):
        _, findings, _ = audit_rows(self._rated_sales())
        self.assertNotIn("fee-rate-outlier", codes(findings))

    def test_high_fee_outlier(self):
        _, findings, _ = audit_rows(
            self._rated_sales(high_fee="-8.00"))
        self.assertIn("fee-rate-outlier", codes(findings))

    def test_low_fee_outlier(self):
        _, findings, _ = audit_rows(
            self._rated_sales(high_fee="-0.01"))
        self.assertIn("fee-rate-outlier", codes(findings))

    def test_few_sales_not_judged(self):
        rows = self._rated_sales(high_fee="-8.00")[:3]
        _, findings, _ = audit_rows(rows)
        self.assertNotIn("fee-rate-outlier", codes(findings))

    def test_wider_fee_tolerance_quiet(self):
        _, findings, _ = audit_rows(
            self._rated_sales(high_fee="-8.00"),
            fee_rate_tolerance=Decimal("0.50"))
        self.assertNotIn("fee-rate-outlier", codes(findings))

    def test_fee_exceeds_total_error(self):
        row = sale(gross="5.00", **{"Tip": "0.00"})
        total = Decimal(row["Total Collected"])
        row["Fees"] = "-9.00"
        row["Net Total"] = str(total - Decimal("9.00"))
        _, findings, _ = audit_rows([row])
        self.assertIn("fee-exceeds-total", codes(findings))

    def test_missing_fee_card_warns(self):
        row = sale()
        row["Fees"] = ""
        _, findings, _ = audit_rows([row])
        self.assertIn("missing-fee", codes(findings))

    def test_cash_sale_not_in_fee_median(self):
        rows = self._rated_sales()
        rows.append(sale(pay="PAY50", gross="10.00",
                         time="18:00:00",
                         **{"Source": "Cash"}))
        _, findings, _ = audit_rows(rows)
        self.assertEqual(findings, [])


class SourceTipTaxTests(unittest.TestCase):
    def test_cash_with_fees_warns(self):
        row = sale(**{"Source": "Cash"})
        total = Decimal(row["Total Collected"])
        row["Fees"] = "-1.00"
        row["Net Total"] = str(total - Decimal("1.00"))
        _, findings, _ = audit_rows([row])
        self.assertIn("cash-with-fees", codes(findings))

    def test_cash_zero_fee_quiet(self):
        _, findings, _ = audit_rows(
            [sale(**{"Source": "Cash"})])
        self.assertEqual(findings, [])

    def test_card_zero_fee_warns(self):
        row = sale()
        row["Fees"] = "0.00"
        row["Net Total"] = row["Total Collected"]
        _, findings, _ = audit_rows([row])
        self.assertIn("card-zero-fee", codes(findings))

    def test_card_by_brand_only(self):
        row = sale(**{"Source": "Square Register"})
        row["Fees"] = "0.00"
        row["Net Total"] = row["Total Collected"]
        _, findings, _ = audit_rows([row])
        self.assertIn("card-zero-fee", codes(findings))

    def test_tip_rate_outlier(self):
        _, findings, _ = audit_rows(
            [sale(gross="18.00", **{"Tip": "12.00"})])
        self.assertIn("tip-rate-outlier", codes(findings))

    def test_normal_tip_quiet(self):
        _, findings, _ = audit_rows([sale()])
        self.assertNotIn("tip-rate-outlier", codes(findings))

    def test_tip_exactly_at_max_quiet(self):
        _, findings, _ = audit_rows(
            [sale(gross="20.00", **{"Tip": "10.00"})])
        self.assertNotIn("tip-rate-outlier", codes(findings))

    def test_custom_tip_max(self):
        _, findings, _ = audit_rows(
            [sale()], tip_rate_max=Decimal("0.10"))
        self.assertIn("tip-rate-outlier", codes(findings))

    def test_tax_on_zero_net_warns(self):
        row = make_row(**{"Gross Sales": "20.00",
                          "Discounts": "-20.00",
                          "Tip": "0.00", "Tax": "1.60"})
        total = Decimal("1.60")
        row["Total Collected"] = "1.60"
        row["Fees"] = "-0.14"
        row["Net Total"] = "1.46"
        _, findings, _ = audit_rows([row])
        self.assertIn("tax-on-zero-net", codes(findings))

    def test_tax_on_normal_net_quiet(self):
        _, findings, _ = audit_rows([sale()])
        self.assertNotIn("tax-on-zero-net", codes(findings))


class DateDepositLocationTests(unittest.TestCase):
    def test_missing_date_error(self):
        _, findings, _ = audit_rows([sale(date="")])
        self.assertIn("missing-date", codes(findings))

    def test_invalid_date_error(self):
        _, findings, _ = audit_rows([sale(date="garbage")])
        self.assertIn("invalid-date", codes(findings))

    def test_deposit_before_transaction_error(self):
        _, findings, _ = audit_rows(
            [sale(date="12/10/2026",
                  **{"Deposit Date": "12/09/2026"})])
        self.assertIn("deposit-before-transaction",
                      codes(findings))

    def test_deposit_same_day_quiet(self):
        _, findings, _ = audit_rows(
            [sale(date="12/10/2026",
                  **{"Deposit Date": "12/10/2026"})])
        self.assertEqual(findings, [])

    def test_invalid_deposit_date_warns(self):
        _, findings, _ = audit_rows(
            [sale(**{"Deposit Date": "garbage"})])
        self.assertIn("invalid-deposit-date", codes(findings))

    def test_missing_location_warns(self):
        rows = [sale(pay="PAY1"),
                sale(pay="PAY2", gross="30.00",
                     time="11:00:00", **{"Location": ""})]
        _, findings, _ = audit_rows(rows)
        self.assertIn("missing-location", codes(findings))

    def test_no_locations_at_all_quiet(self):
        rows = [sale(pay="PAY1", **{"Location": ""}),
                sale(pay="PAY2", gross="30.00",
                     time="11:00:00", **{"Location": ""})]
        _, findings, _ = audit_rows(rows)
        self.assertNotIn("missing-location", codes(findings))

    def test_missing_deposit_id_warns(self):
        rows = [sale(pay="PAY1"),
                sale(pay="PAY2", gross="30.00",
                     time="11:00:00",
                     **{"Deposit ID": "",
                        "Deposit Date": ""})]
        _, findings, _ = audit_rows(rows)
        self.assertIn("missing-deposit-id", codes(findings))

    def test_mixed_time_zone_warns_once(self):
        rows = [sale(pay="PAY1"),
                sale(pay="PAY2", gross="30.00",
                     time="11:00:00",
                     **{"Time Zone": "EST"}),
                sale(pay="PAY3", gross="40.00",
                     time="12:00:00",
                     **{"Time Zone": "PST"})]
        _, findings, _ = audit_rows(rows)
        mixed = [f for f in findings
                 if f.code == "mixed-time-zone"]
        self.assertEqual(len(mixed), 1)

    def test_single_time_zone_quiet(self):
        _, findings, _ = audit_rows([sale()])
        self.assertNotIn("mixed-time-zone", codes(findings))

    def test_date_outlier_warns(self):
        rows = [sale(pay="PAY%d" % n,
                     gross=str(15 + n),
                     date="12/%02d/2026" % n,
                     time="1%d:00:00" % n,
                     **{"Deposit Date": "12/20/2026"})
                for n in range(1, 7)]
        rows.append(sale(pay="PAY99", gross="22.00",
                         date="03/01/2026",
                         **{"Deposit Date": "03/02/2026"}))
        _, findings, _ = audit_rows(rows)
        self.assertIn("date-outlier", codes(findings))

    def test_wider_outlier_days_quiet(self):
        rows = [sale(pay="PAY%d" % n,
                     gross=str(15 + n),
                     date="12/%02d/2026" % n,
                     time="1%d:00:00" % n,
                     **{"Deposit Date": "12/20/2026"})
                for n in range(1, 7)]
        rows.append(sale(pay="PAY99", gross="22.00",
                         date="03/01/2026",
                         **{"Deposit Date": "03/02/2026"}))
        _, findings, _ = audit_rows(rows, outlier_days=400)
        self.assertNotIn("date-outlier", codes(findings))

    def test_negative_deposit_batch_warns(self):
        rows = [sale(pay="PAY1"),
                refund(pay="PAY2", gross="-77.77")]
        _, findings, _ = audit_rows(rows)
        self.assertIn("negative-deposit-batch",
                      codes(findings))

    def test_positive_deposit_batch_quiet(self):
        _, findings, _ = audit_rows([sale(), refund()])
        self.assertNotIn("negative-deposit-batch",
                         codes(findings))


class SummaryTests(unittest.TestCase):
    def test_counts(self):
        _, _, summary = audit_rows([sale(), refund()])
        self.assertEqual(summary["rows"], 2)
        self.assertEqual(summary["payments"], 2)
        self.assertEqual(summary["sales"], 1)
        self.assertEqual(summary["refunds"], 1)

    def test_money_totals(self):
        _, _, summary = audit_rows([sale(), refund()])
        self.assertEqual(summary["gross_sales"], "0.00")
        self.assertEqual(summary["net_sales"], "0.00")
        self.assertEqual(summary["total_collected"], "0.00")
        self.assertEqual(summary["fees"], "0.00")
        self.assertEqual(summary["net_total"], "0.00")
        self.assertEqual(summary["refund_total"], "20.00")

    def test_fee_share_and_refund_rate(self):
        _, _, summary = audit_rows([sale(), refund()])
        self.assertIsNotNone(summary["fee_share_percent"])
        self.assertEqual(summary["refund_rate_percent"], 100.0)

    def test_deposit_batches(self):
        rows = [sale(pay="PAY1"),
                sale(pay="PAY2", gross="30.00",
                     time="11:00:00",
                     **{"Deposit ID": "DEP-2",
                        "Deposit Date": "12/08/2026"})]
        _, _, summary = audit_rows(rows)
        self.assertEqual(summary["deposits"], 2)
        batches = {b["deposit_id"]: b
                   for b in summary["deposit_batches"]}
        self.assertEqual(batches["DEP-1"]["rows"], 1)
        self.assertEqual(batches["DEP-2"]["deposit_dates"],
                         ["2026-12-08"])

    def test_deposit_batch_net_total(self):
        _, _, summary = audit_rows([sale(), refund()])
        batch = summary["deposit_batches"][0]
        self.assertEqual(batch["net_total"], "0.00")
        self.assertEqual(batch["rows"], 2)

    def test_monthly_two_months(self):
        rows = [sale(pay="PAY1", date="11/15/2026",
                     **{"Deposit Date": "11/16/2026"}),
                sale(pay="PAY2", gross="30.00",
                     date="12/15/2026",
                     **{"Deposit Date": "12/16/2026"})]
        _, _, summary = audit_rows(rows)
        self.assertEqual(
            [m["month"] for m in summary["monthly"]],
            ["2026-11", "2026-12"])

    def test_per_location_table(self):
        rows = [sale(pay="PAY1"),
                sale(pay="PAY2", gross="30.00",
                     time="11:00:00",
                     **{"Location": "Uptown"})]
        _, _, summary = audit_rows(rows)
        self.assertEqual(summary["locations"], 2)
        names = {e["location"]
                 for e in summary["per_location"]}
        self.assertEqual(names, {"Downtown", "Uptown"})

    def test_location_risk(self):
        row = sale()
        row["Net Total"] = "99.00"
        _, _, summary = audit_rows([row])
        entry = summary["per_location"][0]
        self.assertEqual(entry["errors"], 1)
        self.assertEqual(entry["score"], 10)
        self.assertEqual(entry["risk"], "MEDIUM")

    def test_health_score_formula(self):
        row = sale()
        row["Net Total"] = "99.00"
        _, _, summary = audit_rows([row])
        self.assertEqual(summary["health_score"], 0)

    def test_clean_health_100(self):
        _, _, summary = audit_rows([sale()])
        self.assertEqual(summary["health_score"], 100)

    def test_date_range(self):
        rows = [sale(pay="PAY1", date="12/01/2026",
                     **{"Deposit Date": "12/02/2026"}),
                sale(pay="PAY2", gross="30.00",
                     date="12/20/2026",
                     **{"Deposit Date": "12/21/2026"})]
        _, _, summary = audit_rows(rows)
        self.assertEqual(summary["date_from"], "2026-12-01")
        self.assertEqual(summary["date_to"], "2026-12-20")

    def test_findings_by_code(self):
        row = sale()
        row["Net Total"] = "99.00"
        _, _, summary = audit_rows([row])
        self.assertEqual(
            summary["findings_by_code"],
            {"net-total-mismatch": 1})

    def test_source_and_brand_counts(self):
        rows = [sale(pay="PAY1"),
                sale(pay="PAY2", gross="10.00",
                     time="11:00:00",
                     **{"Source": "Cash"})]
        _, _, summary = audit_rows(rows)
        self.assertEqual(summary["source_counts"],
                         {"card": 1, "cash": 1})
        self.assertEqual(summary["card_brand_counts"],
                         {"visa": 1, "(blank)": 1})

    def test_empty_rows_summary(self):
        _, findings, summary = audit_text(make_text([]))
        self.assertEqual(summary["rows"], 0)
        self.assertEqual(summary["health_score"], 100)
        self.assertEqual(findings, [])


class CliTests(unittest.TestCase):
    def run_cli(self, argv, stdin_text=None):
        out = io.StringIO()
        err = io.StringIO()
        old_stdin = sys.stdin
        if stdin_text is not None:
            sys.stdin = io.StringIO(stdin_text)
        try:
            with redirect_stdout(out), redirect_stderr(err):
                code = doctor.main(argv)
        finally:
            sys.stdin = old_stdin
        return code, out.getvalue(), err.getvalue()

    def write_tmp(self, text):
        handle = tempfile.NamedTemporaryFile(
            "w", suffix=".csv", delete=False)
        handle.write(text)
        handle.close()
        self.addCleanup(os.unlink, handle.name)
        return handle.name

    def test_statement_match_stays_quiet(self):
        path = os.path.join(EXAMPLES, "clean.csv")
        bank = self.write_tmp(
            "Posted_Date;Credit Amount;Description;Memo\n"
            "12/03/2026;50,71;Transfer;Square Inc\n"
            "12/04/2026;;Square debit;Debit\n"
            "12/06/2026;9,29;SQUAREUP;Batch\n"
            "12/11/2026;46,13;SQ * Deposit;\n")
        args = [path, "--strict", "--as-of", "2026-12-23"]
        baseline = self.run_cli(args)
        self.assertEqual(baseline[0], 0)
        self.assertEqual(self.run_cli(
            args + ["--statement", bank]), baseline)

    def test_statement_missing_credit(self):
        code, out, _ = self.run_cli([
            os.path.join(EXAMPLES, "clean.csv"), "--strict",
            "--as-of", "2026-12-23",
            "--statement", os.path.join(
                EXAMPLES, "statement-missing.csv"), "--json"])
        self.assertEqual(code, 1)
        report = json.loads(out)
        self.assertEqual(report["summary"]["warnings"], 1)
        item, = report["findings"]
        self.assertEqual(item["code"], "missing-bank-credit")
        self.assertEqual(item["subject"], "DEP-2")
        self.assertIn("9.29", item["message"])

    def test_statement_extra_credit_and_debit(self):
        bank = self.write_tmp(
            "Date,Description,Amount\n"
            "2026-12-03,Square Inc,50.71\n"
            "2026-12-06,Square Inc,9.29\n"
            "2026-12-08,Square Inc,46.13\n"
            "2026-12-08,Square Inc,-46.13\n"
            "2026-12-08,Square private memo,46.13\n")
        code, out, _ = self.run_cli([
            os.path.join(EXAMPLES, "clean.csv"),
            "--as-of", "2026-12-23",
            "--statement", bank, "--format", "csv"])
        self.assertEqual(code, 0)
        item, = csv.DictReader(io.StringIO(out))
        self.assertEqual(item["code"], "unexplained-bank-credit")
        self.assertIn("46.13", item["message"])
        self.assertIn("2026-12-08", item["message"])
        self.assertNotIn("private memo", out)

    def test_statement_never_reuses_a_credit(self):
        a = sale("A")
        b = sale("B", time="11:00:00", **{"Deposit ID": "DEP-2"})
        bank = self.write_tmp(
            "Date,Amount\n2026-12-07,%s\n" % a["Net Total"])
        _, out, _ = self.run_cli(
            ["-", "--as-of", "2026-12-23",
             "--statement", bank, "--json"], make_text([a, b]))
        item, = json.loads(out)["findings"]
        self.assertEqual(item["code"], "missing-bank-credit")

    def test_statement_overlapping_date_windows(self):
        a = sale("A", **{"Deposit Date": "12/10/2026"})
        b = sale("B", time="11:00:00", **{"Deposit ID": "DEP-2"})
        # A can move to the 13th. Only the 7th works for B.
        bank = self.write_tmp(
            "Date,Amount\n2026-12-07,%s\n2026-12-13,%s\n"
            % (a["Net Total"], b["Net Total"]))
        _, out, _ = self.run_cli(
            ["-", "--as-of", "2026-12-23",
             "--statement", bank, "--json"], make_text([a, b]))
        self.assertEqual(json.loads(out)["findings"], [])

    def test_statement_outside_window_or_wrong_amount(self):
        row = sale()
        for date, amount in [("12/11/2026", row["Net Total"]),
                             ("12/07/2026", "0.01")]:
            with self.subTest(date=date):
                bank = self.write_tmp(
                    "Date,Amount\n%s,%s\n" % (date, amount))
                _, out, _ = self.run_cli(
                    ["-", "--as-of", "2026-12-23",
                     "--statement", bank], make_text([row]))
                self.assertIn("missing-bank-credit", out)
                self.assertIn("unexplained-bank-credit", out)

    def test_statement_incomplete_or_nonpositive_deposits(self):
        for amount, date, expected in [
                ("0", "", []), ("-12.50", "12/07/2026", []),
                ("12.50", "", ["unverifiable-deposit"]),
                ("", "12/07/2026", ["unverifiable-deposit"])]:
            with self.subTest(amount=amount, date=date):
                rows, _, _ = audit_rows([
                    sale(**{"Net Total": amount, "Deposit Date": date})])
                self.assertEqual(codes(
                    doctor.reconcile_statement(rows, {})), expected)

    def test_statement_bad_input(self):
        for text in ("Date,Balance\n", "Date,Amount\nbad,3\n",
                     "Date,Amount\n12/08/2026,\n",
                     "Date,Amount\n12/08/2026,0.001\n",
                     "Date,Amount\n12/08/2026,1e400\n",
                     "Date,Amount\n12/08/2026,n/a\n"):
            with self.subTest(text=text):
                code, out, err = self.run_cli([
                    os.path.join(EXAMPLES, "clean.csv"),
                    "--statement", self.write_tmp(text)])
                self.assertEqual((code, out), (2, ""))
                self.assertIn("statement", err)

    def test_clean_exit_zero(self):
        path = self.write_tmp(make_text([sale()]))
        code, out, _ = self.run_cli([path, "--as-of",
                                     "2026-12-23"])
        self.assertEqual(code, 0)
        self.assertIn("Health score: 100/100", out)

    def test_messy_exit_one(self):
        row = sale()
        row["Net Total"] = "99.00"
        path = self.write_tmp(make_text([row]))
        code, _, _ = self.run_cli([path, "--as-of",
                                   "2026-12-23"])
        self.assertEqual(code, 1)

    def test_warnings_only_default_exit_zero(self):
        path = os.path.join(EXAMPLES, "warnings-only.csv")
        code, _, _ = self.run_cli([path, "--as-of",
                                   "2026-12-23"])
        self.assertEqual(code, 0)

    def test_warnings_only_strict_exit_one(self):
        path = os.path.join(EXAMPLES, "warnings-only.csv")
        code, _, _ = self.run_cli([path, "--as-of",
                                   "2026-12-23", "--strict"])
        self.assertEqual(code, 1)

    def test_check_flag(self):
        path = os.path.join(EXAMPLES, "warnings-only.csv")
        code, _, _ = self.run_cli([path, "--as-of",
                                   "2026-12-23", "--check"])
        self.assertEqual(code, 0)

    def test_fail_on_never(self):
        path = os.path.join(EXAMPLES, "sample.csv")
        code, _, _ = self.run_cli(
            [path, "--as-of", "2026-12-23",
             "--fail-on", "never"])
        self.assertEqual(code, 0)

    def test_fail_on_warning(self):
        path = os.path.join(EXAMPLES, "warnings-only.csv")
        code, _, _ = self.run_cli(
            [path, "--as-of", "2026-12-23",
             "--fail-on", "warning"])
        self.assertEqual(code, 1)

    def test_json_output(self):
        path = os.path.join(EXAMPLES, "clean.csv")
        code, out, _ = self.run_cli(
            [path, "--as-of", "2026-12-23", "--json"])
        self.assertEqual(code, 0)
        report = json.loads(out)
        self.assertEqual(report["tool"],
                         "square-payment-doctor")
        self.assertEqual(report["summary"]["rows"], 8)
        self.assertEqual(report["findings"], [])

    def test_json_money_is_string(self):
        path = os.path.join(EXAMPLES, "clean.csv")
        _, out, _ = self.run_cli(
            [path, "--as-of", "2026-12-23", "--json"])
        report = json.loads(out)
        self.assertIsInstance(
            report["summary"]["net_total"], str)

    def test_csv_format(self):
        path = os.path.join(EXAMPLES, "sample.csv")
        code, out, _ = self.run_cli(
            [path, "--as-of", "2026-12-23",
             "--format", "csv"])
        self.assertEqual(code, 1)
        lines = out.strip().splitlines()
        self.assertEqual(
            lines[0], "subject,code,severity,message,line")
        self.assertGreater(len(lines), 10)

    def test_missing_file_exit_two(self):
        code, _, err = self.run_cli(["/no/such/file.csv"])
        self.assertEqual(code, 2)
        self.assertIn("error:", err)

    def test_bad_as_of_exit_two(self):
        path = self.write_tmp(make_text([sale()]))
        code, _, _ = self.run_cli([path, "--as-of", "junk"])
        self.assertEqual(code, 2)

    def test_negative_tolerance_exit_two(self):
        path = self.write_tmp(make_text([sale()]))
        code, _, _ = self.run_cli(
            [path, "--tolerance", "-1"])
        self.assertEqual(code, 2)

    def test_negative_outlier_days_exit_two(self):
        path = self.write_tmp(make_text([sale()]))
        code, _, _ = self.run_cli(
            [path, "--outlier-days", "-1"])
        self.assertEqual(code, 2)

    def test_stdin(self):
        code, out, _ = self.run_cli(
            ["-", "--as-of", "2026-12-23"],
            stdin_text=make_text([sale()]))
        self.assertEqual(code, 0)
        self.assertIn("Rows: 1", out)

    def test_out_file(self):
        path = self.write_tmp(make_text([sale()]))
        out_path = path + ".out"
        self.addCleanup(
            lambda: os.path.exists(out_path)
            and os.unlink(out_path))
        code, out, _ = self.run_cli(
            [path, "--as-of", "2026-12-23",
             "--out", out_path])
        self.assertEqual(code, 0)
        self.assertEqual(out, "")
        with open(out_path) as handle:
            self.assertIn("square-payment-doctor",
                          handle.read())

    def test_max_examples_truncates(self):
        rows = []
        for n in range(1, 9):
            row = sale(pay="PAY%d" % n,
                       gross=str(10 + n),
                       time="1%d:00:00" % n)
            row["Net Total"] = "99.00"
            rows.append(row)
        path = self.write_tmp(make_text(rows))
        code, out, _ = self.run_cli(
            [path, "--as-of", "2026-12-23",
             "--max-examples", "2"])
        self.assertEqual(code, 1)
        self.assertIn("and 6 more", out)

    def test_verbose_shows_all(self):
        rows = []
        for n in range(1, 9):
            row = sale(pay="PAY%d" % n,
                       gross=str(10 + n),
                       time="1%d:00:00" % n)
            row["Net Total"] = "99.00"
            rows.append(row)
        path = self.write_tmp(make_text(rows))
        _, out, _ = self.run_cli(
            [path, "--as-of", "2026-12-23", "--verbose"])
        self.assertNotIn("more (use --verbose)", out)


class SampleTests(unittest.TestCase):
    def load(self, name):
        path = os.path.join(EXAMPLES, name)
        rows, findings = doctor.parse_transactions(
            path, AS_OF)
        findings.extend(doctor.audit(
            rows, AS_OF, doctor.default_opts()))
        return rows, findings, doctor.summarize(rows, findings)

    def test_clean_sample(self):
        _, findings, summary = self.load("clean.csv")
        self.assertEqual(summary["rows"], 8)
        self.assertEqual(summary["errors"], 0)
        self.assertEqual(summary["warnings"], 0)
        self.assertEqual(summary["health_score"], 100)
        self.assertEqual(findings, [])

    def test_clean_sample_totals(self):
        _, _, summary = self.load("clean.csv")
        self.assertEqual(summary["gross_sales"], "95.00")
        self.assertEqual(summary["net_total"], "106.13")
        self.assertEqual(summary["deposits"], 3)

    def test_warnings_only_sample(self):
        _, _, summary = self.load("warnings-only.csv")
        self.assertEqual(summary["rows"], 9)
        self.assertEqual(summary["errors"], 0)
        self.assertEqual(summary["warnings"], 7)
        self.assertEqual(summary["health_score"], 85)

    def test_messy_sample_counts(self):
        _, _, summary = self.load("sample.csv")
        self.assertEqual(summary["rows"], 31)
        self.assertEqual(summary["errors"], 16)
        self.assertEqual(summary["warnings"], 15)
        self.assertEqual(summary["health_score"], 39)

    def test_messy_sample_covers_core_checks(self):
        _, findings, _ = self.load("sample.csv")
        found = set(codes(findings))
        for code in ("net-sales-mismatch",
                     "total-collected-mismatch",
                     "net-total-mismatch", "positive-fee",
                     "fee-rate-outlier",
                     "duplicate-payment-id", "duplicate-row",
                     "refund-no-original",
                     "negative-gross-not-refund",
                     "invalid-qty",
                     "deposit-before-transaction",
                     "missing-location", "mixed-time-zone",
                     "date-outlier", "tip-rate-outlier",
                     "tax-on-zero-net", "cash-with-fees",
                     "card-zero-fee", "malformed-row"):
            self.assertIn(code, found)

    def test_messy_sample_deposit_batches(self):
        _, _, summary = self.load("sample.csv")
        self.assertEqual(summary["deposits"], 9)
        self.assertTrue(summary["deposit_batches"])


if __name__ == "__main__":
    unittest.main()
