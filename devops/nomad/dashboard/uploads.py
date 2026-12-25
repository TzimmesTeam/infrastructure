"""Validate the CSV envelope before submitting it to the standard Data Prep queue."""
import csv
import io
from datetime import datetime

LIMIT = 25 * 1024 * 1024
REQUIRED = "report_dttm deal_id discriminator current_principal_amt maturity_dttm rate_type_cd interest_rate day_convention_cd".split()


def normalize(body, report_date):
    try:
        text = body.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise ValueError("Сохраните CSV в кодировке UTF-8.") from None
    if not text.strip() or "\0" in text:
        raise ValueError("Нужен непустой текстовый CSV.")
    first = text.split("\n", 1)[0]
    reader = csv.reader(io.StringIO(text, newline=""), delimiter=max(";,", key=first.count), strict=True)
    stream = io.StringIO()
    writer = csv.writer(stream, delimiter=";", lineterminator="\r\n")
    dates = {datetime.fromisoformat(report_date).strftime(fmt) for fmt in ("%Y-%m-%d", "%d.%m.%Y", "%d/%m/%Y")}
    seen = set()
    try:
        header = [s.strip() for s in next(reader)]
        missing = [s for s in REQUIRED if s not in header]
        if missing:
            raise ValueError("Не хватает колонок: " + ", ".join(missing))
        if len(set(header)) != len(header):
            raise ValueError("Названия колонок не должны повторяться.")
        writer.writerow(header)
        date, key = header.index("report_dttm"), header.index("deal_id")
        for row in reader:
            if not row:
                continue
            prefix = f"Строка {reader.line_num}. "
            if len(row) != len(header):
                raise ValueError(prefix + f"Ожидалось полей: {len(header)}, получено: {len(row)}.")
            if row[date].strip() not in dates:
                raise ValueError(prefix + "Дата отчёта должна совпадать с датой кривых " + report_date)
            value = row[key].strip()
            if not value.isascii() or not value.isdecimal() or len(value) > 19 or int(value) >= 2**63:
                raise ValueError(prefix + "Проверьте номер сделки.")
            if int(value) in seen:
                raise ValueError(prefix + "Повторяется номер сделки " + value)
            seen.add(int(value))
            writer.writerow(row)
    except csv.Error:
        raise ValueError(f"Проверьте кавычки и длину полей в строке {reader.line_num}.") from None
    if not seen:
        raise ValueError("После заголовка нужна хотя бы одна сделка.")
    return stream.getvalue().encode(), len(seen)
