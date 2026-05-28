from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse

from app.adapters.xianyu import create_xianyu_adapter
from app.api import router
from app.core.config import Settings
from app.core.database import Database
from app.core.errors import AppError
from app.scheduler import BackgroundScheduler


def create_app(db_path=None):
    settings = Settings.from_env(db_path=db_path)
    app = FastAPI(title="Xianyu Auto API", version="0.1.0")
    app.state.settings = settings
    app.state.db = Database(settings.db_path)
    app.state.adapter = create_xianyu_adapter(settings)
    app.state.scheduler = BackgroundScheduler(app.state.db, settings, app.state.adapter)

    @app.on_event("startup")
    async def startup_scheduler():
        if settings.scheduler_enabled:
            await app.state.scheduler.start()

    @app.on_event("shutdown")
    async def shutdown_scheduler():
        await app.state.scheduler.stop()

    @app.exception_handler(AppError)
    async def app_error_handler(request: Request, exc: AppError):
        return JSONResponse(
            status_code=exc.status_code,
            content={"success": False, "data": None, "error": {"code": exc.code, "message": exc.message}},
        )

    @app.exception_handler(KeyError)
    async def key_error_handler(request: Request, exc: KeyError):
        return JSONResponse(
            status_code=400,
            content={"success": False, "data": None, "error": {"code": "BAD_REQUEST", "message": "missing field: %s" % exc}},
        )

    @app.get("/health")
    def health():
        return {"success": True, "data": {"status": "ok", "adapter": settings.adapter_mode}, "error": None}

    @app.get("/", response_class=HTMLResponse)
    def dashboard_page():
        return """
<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>Xianyu Auto Dashboard</title>
  <style>
    body{font-family:Arial,'Microsoft YaHei',sans-serif;margin:0;background:#f6f7fb;color:#1f2937}.wrap{max-width:1100px;margin:32px auto;padding:0 20px}h1{margin-bottom:6px}.muted{color:#6b7280}.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(180px,1fr));gap:14px;margin:22px 0}.card{background:#fff;border-radius:14px;padding:18px;box-shadow:0 6px 20px rgba(0,0,0,.06)}.num{font-size:30px;font-weight:700;margin-top:8px}.warn{color:#b45309}.ok{color:#047857}table{width:100%;border-collapse:collapse;background:#fff;border-radius:14px;overflow:hidden;box-shadow:0 6px 20px rgba(0,0,0,.06)}td,th{padding:12px;border-bottom:1px solid #eef2f7;text-align:left}button{border:0;border-radius:10px;background:#2563eb;color:white;padding:10px 14px;cursor:pointer}
  </style>
</head>
<body><div class="wrap">
  <h1>闲鱼自动发货 Dashboard</h1><div class="muted">账户、商品、订单、库存和任务概览</div>
  <button onclick="loadAll()">刷新</button>
  <div id="cards" class="grid"></div>
  <h2>低库存预警</h2><table><thead><tr><th>卡密类型</th><th>未用库存</th><th>阈值</th></tr></thead><tbody id="low"></tbody></table>
</div><script>
async function api(path){const r=await fetch(path);const b=await r.json();if(!b.success)throw new Error(b.error&&b.error.message||'api error');return b.data}
function tile(label,value,cls=''){return `<div class="card"><div class="muted">${label}</div><div class="num ${cls}">${value}</div></div>`}
async function loadAll(){const d=await api('/api/v1/stats/dashboard');const low=await api('/api/v1/stats/low-stock');cards.innerHTML=[tile('活跃账户',d.accounts.active,'ok'),tile('在售商品',d.products.on_sale,'ok'),tile('待/已付款订单',d.orders.paid),tile('已发货订单',d.orders.delivered,'ok'),tile('人工处理',d.orders.manual_required,'warn'),tile('未用卡密',d.cards.unused),tile('已发卡密',d.cards.delivered),tile('发货任务',d.delivery.tasks)].join('');document.getElementById('low').innerHTML=low.map(x=>`<tr><td>${x.name}</td><td>${x.unused}</td><td>${x.low_stock_threshold}</td></tr>`).join('')||'<tr><td colspan="3">暂无低库存</td></tr>'}
loadAll().catch(e=>alert(e.message));
</script></body></html>
"""

    app.include_router(router)
    return app


app = create_app()
