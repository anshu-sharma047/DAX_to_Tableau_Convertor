from backend.converter import convert_locally
from backend.main import ConvertRequest, convert, health, home


def test_average_and_strip_table_qualification():
    result = convert_locally("AVERAGE('Sales_Data'[Net Sales])")
    assert result.tableau == "AVG([Net Sales])"
    assert result.needs_ai is False
    assert result.warnings == []


def test_distinctcount_booleans_and_not_keyword():
    result = convert_locally("IF(DISTINCTCOUNT(Orders[Customer ID]) > 5 && NOT [IsReturned] || ISBLANK([Notes]), 1, 0)")
    assert result.tableau == "IF COUNTD([Customer ID]) > 5 AND NOT [IsReturned] OR ISNULL([Notes]) THEN 1 ELSE 0 END"
    assert result.needs_ai is False


def test_simple_if_with_nested_sum_and_strings():
    result = convert_locally('IF(SUM(\'Sales_Data\'[Sales]) > 1000, "High", "Standard")')
    assert result.tableau == 'IF SUM([Sales]) > 1000 THEN "High" ELSE "Standard" END'
    assert result.needs_ai is False


def test_divide_and_coalesce():
    result = convert_locally("DIVIDE(COALESCE([Margin], 0), [Sales], 0)")
    assert result.tableau == "IIF([Sales] = 0 OR ISNULL([Sales]), 0, ZN([Margin]) / [Sales])"
    assert result.needs_ai is False


def test_multiple_tables_add_warning_and_return_field_not_false_triggered():
    result = convert_locally("SUM('Orders'[Sales]) - SUM('Returns'[Return Amount])")
    assert result.tableau == "SUM([Sales]) - SUM([Return Amount])"
    assert result.needs_ai is False
    assert any("Multiple Power BI tables" in warning for warning in result.warnings)


def test_measure_assignment_and_nested_if_flattening():
    dax = """Sales Performance =
IF(
    SUM('Sales_Data'[Sales]) > 1000,
    "High",
    IF(
        SUM('Sales_Data'[Sales]) > 500,
        "Medium",
        "Low"
    )
)"""
    result = convert_locally(dax)
    assert result.needs_ai is False
    assert result.tableau == (
        'IF SUM([Sales]) > 1000 THEN "High"\n'
        'ELSEIF SUM([Sales]) > 500 THEN "Medium"\n'
        'ELSE "Low"\n'
        "END"
    )


def test_complex_dax_routes_to_ai():
    calc = convert_locally("CALCULATE(SUM('Sales'[Amount]), 'Sales'[Region] = \"West\")")
    assert calc.needs_ai is True
    assert calc.tableau == ""
    assert convert_locally("VAR x = SUM([Sales]) RETURN x * 2").needs_ai is True


def test_api_handlers_and_frontend_html():
    assert health()["status"] == "ok"
    html = home()
    assert 'id="daxExpression"' in html
    assert 'id="tableauExpression"' in html

    converted = convert(ConvertRequest(expression="AVERAGE('Sales'[Amount])", use_ai=False))
    assert converted["tableau"] == "AVG([Amount])"
    assert converted["method"] == "local-rules"
