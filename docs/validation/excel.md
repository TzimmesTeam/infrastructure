# Independent Excel case

Run locally from infrastructure:

~~~sh
python3 scripts/check_excel.py "$HOME/Downloads/Расчеты_Analytics_1 сделка.xlsx" "$HOME/Downloads/дисконт факторы 3108 (1).xlsx"
~~~

The script verifies workbook hashes before opening the pinned sheets. Analytics
sheet “1 сделка” uses report date 2022-08-31. Do not join this deal to MAI by ID.
Rows 19–352 contain 334 payments (G), bucket labels (I) and cached base/stress
PVs (J/L). Match labels, not positions: Analytics skips H in its factor table.
The 3108 sheet quotes PV per 100 units in rows 8 and 9 across 19 buckets.
Row 5 labels the shock “Непараллельный сдвиг (короткие вниз)”. Dividing by 100
gives the multipliers. Both sets match the corresponding Analytics factors
to within 5e-14 per 100. No tenors or factors from the other workbooks are substituted.

Cached K353 = 2056999.4971249553, M353 = 1892477.0845143073.
N353 = M353 − K353 (stress minus base), cached −164522.41261064797.
Decimal replay of the cached payments with the separate factors produces
2056999.497124957622127890919, 1892477.084514289153220560680 and
−164522.412610668468907330239. The diagnostic tolerances are 1e-8 per payment
and 1e-7 per total, not approved rounding rules. This does not prove exact parity.

“Портфель 5 сделок” contains broken references in every cell B3:G6, with cached
errors including dependent totals. Do not replace them with zero. Obtain the
missing source ranges before recalculating a copy. The single-deal check uses
cached payment dates, amounts and buckets; it does not prove the calendar,
bucket boundaries, generation of the cash flows, or the other five shocks.
The assignment, IRRBB workbook, query export and stress workbook have separate
diagnostic pins and are not release inputs by implication.
