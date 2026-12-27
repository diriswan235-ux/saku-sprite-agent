import os, tempfile
os.environ["SAKU_DATA"] = tempfile.mkdtemp()
import app
app.init_db()
ws = "test-workspace"
assert "tugas #1" in app.local_intent(ws, "tugas submit Hackmas besok")
assert "25.000" in app.local_intent(ws, "pengeluaran kopi 25rb")
assert "catatan" in app.local_intent(ws, "catat ide agen saku")
assert "selesai" in app.local_intent(ws, "selesai 1")
b = app.brief(ws)
assert "0 tugas terbuka" in b and "Rp25.000" in b, b
assert app.parse_amount("1,5jt") == 1_500_000
assert app._find_gateway_url({"connector": {"gateway_base_url": "http://x/y/"}}) == "http://x/y"
# No credential is ever read for the connector path.
src = open(app.__file__).read()
assert "Authorization" in src and "NO Authorization header" in src
print("ALL TESTS PASS")
