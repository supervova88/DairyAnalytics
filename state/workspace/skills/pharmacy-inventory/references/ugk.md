# Pharmacy inventory: scoped schema observations

## Evidence scope

Observed in metadata inspection and read-only MCP queries in profile work-ugk on 06.12.2026. These findings describe object shape in that publication; they do not establish completeness, accounting policy, or correctness of every inventory report. No raw rows, product names, farm names, or report totals are retained here.

## Confirmed object shape

- `РегистрНакопления.ТоварыНаСкладах`: dimensions include Ферма, Склад, Номенклатура, Серия; resource includes Количество. A successful balance query returned quantity.
- `РегистрНакопления.Себестоимость`: dimensions include Ферма, Склад, Номенклатура, Партия, Серия; resources include Количество, Стоимость and СтоимостьСНДС. A successful balance query returned cost-related values.
- `Справочник.Номенклатура` exposes Тип, ЕдиницаИзмерения and a link `ПрепаратПоКлассификатору` in the inspected metadata.
- The linked medicine classifier `Справочник.ЛекарственныеПрепаратыГАЛЕН` exposes hierarchy/parent information and `ФармацевтическийТип`.

## Interpretation limits

Separate successful balances do not prove that the quantity and cost registers reconcile at the same grain or use the same inclusion rules. The investigation did not independently validate antibiotic membership, classifier completeness, cost valuation, or treatment of batches/series. Do not use the classifier or cost register as a universal answer route; inspect current metadata, periods, dimensions, and accounting meaning for each request. Re-run metadata discovery if the profile/publication changes or the requested measure is not directly supported by the observations above.
