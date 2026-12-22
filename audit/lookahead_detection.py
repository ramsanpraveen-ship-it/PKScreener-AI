import ast
from pathlib import Path

file_path = Path(/Users/gandlapraveenkumar/PKScreener-AI/kite_market_data.py)
with open(file_path, r) as f:
    tree = ast.parse(f.read())

for node in ast.walk(tree):
    if isinstance(node, ast.FunctionDef) and node.name == backtest_signal:
        for stmt in node.body:
            if isinstance(stmt, ast.Expr):
                try:
                    func = stmt.value
                    if isinstance(func, ast.Call):
                        func_name = func.func
                        if isinstance(func_name, ast.Attribute):
                            if func_name.attr == shift and func_name.value.id == df:
                                if isinstance(stmt.value.args[0], ast.Constant) and stmt.value.args[0].n == -1:
                                    print(Look-ahead bias detected in backtest_signal)
                                    exit(1)
                except:
                    pass
print(No look-ahead bias detected)
exit(0)
