import pytest
from scripts import fx3_demo_history as m

def test_refuses_live_env(tmp_path):
    p = tmp_path / ".env.live"; p.write_text("EXNESS_ENVIRONMENT=demo\n")
    with pytest.raises(SystemExit):
        m.load_demo_env(p)

def test_refuses_non_demo(tmp_path):
    p = tmp_path / ".env"; p.write_text("EXNESS_ENVIRONMENT=live\n")
    with pytest.raises(SystemExit):
        m.load_demo_env(p)

def test_scrub_removes_account_and_secrets():
    row = {"deal": {"account_id": "1234567", "comment": "k 1234567", "api_key": "abc"}, "x": 1}
    out = m.scrub(row, ["1234567"])
    assert "1234567" not in str(out) and "abc" not in str(out)
    m.assert_clean(str(out), ["1234567"])

def test_module_has_no_mutation_calls():
    import ast
    tree = ast.parse(open(m.__file__).read())
    imported = {n.module for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)}
    assert "backend.app.exness_demo_client" not in imported
    calls = {n.func.attr for n in ast.walk(tree) if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)}
    assert not calls & {"post", "put", "delete", "patch", "mutate", "request"}
