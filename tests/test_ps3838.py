"""Testes do módulo PS3838 com um site falso local: nada sai para a internet e nenhuma aposta é enviada.

Uso:  python -m pytest tests -q
"""
import json
import time

import pytest
from playwright.sync_api import sync_playwright

from bot import main as m
from bot import odds_db
from bot.casamento import Casador
from bot.config import Config
from bot.modelo import calc_index
from bot.ps3838 import ATIVO_JS, PS3838Site, linhas_da_grade, mesma_selecao, minuto, numero, juntar_ao_jogo, odds_do_intervalo, resultado_envio

UNDER = "77|0|3|4|0|2.25"
ALT = "77|0|3|4|1|2.5"

PAGINA = """<div class="AccountInfoComponent"><div class="balance"><span class="total">1,234.56</span>
<span class="currency">USD</span><i class="icon-eye"></i></div><div class="loginId"><span>x</span></div></div>
<div class="SportMenuItemComponent sp29"><div class="market-tab active">Today</div><div class="market-tab">Early</div>
<div class="market" data-id="1|0">Matches</div><div class="market selected" data-id="100|0">Team Totals</div></div>
<div id="oddspage"><div class="odds-container-live"><table class="events" id="e77"><tr>
<td><span class="live-score">1-0</span><span class="liveInfo">HT </span></td>
<td data-home-team="Al Ahly" data-away-team="Petrojet" data-league-name="Egypt - Premier League">
 <div class="team-name-container"><span>Al Ahly</span><span><i class="card redCard">1</i>Petrojet</span></div></td><td>
<div class="odds"><a class="odds" id="77|0|3|3|0|2.25"><p>2-2.5</p><span>1.934</span></a><div class="style-lock lock-hidden"></div></div>
<div class="odds"><a class="odds" id="77|0|3|4|0|2.25"><p>u</p><span>1.900</span></a><div class="style-lock lock-hidden"></div></div>
<div class="odds"><a class="odds" id="77|0|3|3|1|2.5"><p>2.5</p><span>2.320</span></a><div class="style-lock lock-hidden"></div></div>
<div class="odds"><a class="odds" id="77|0|3|4|1|2.5"><p>u</p><span>1.617</span></a><div class="style-lock lock-hidden"></div></div>
<div class="odds"><a class="odds" id="77|0|3|3|1|2"><p>2</p><span>1.5</span></a><div class="style-lock"></div></div>
<div class="odds"><a class="odds" id="77|1|3|4|0|1"><p>u</p><span>1.8</span></a></div>
<div class="odds"><a class="odds" id="77|0|4|5|0|1.5"><p>o</p><span>1.7</span></a></div>
<div class="odds"><a class="odds" id="77|0|4|6|0|1.5"><p>u</p><span>2.1</span></a></div>
<div class="odds"><a class="odds" id="77|0|2|1|0|0.5"><p>0.5</p><span>1.7</span></a></div>
</td></tr></table></div></div><div class="SingleBetComponent"></div>
<script>
window.cfg = { odd: '1.900', confirma: false, aviso: '' }; window.envios = 0;
for (const c of ['market', 'market-tab']) document.querySelectorAll('.' + c).forEach(e => e.onclick = () => {
  if (window.cfg.travado) return;
  document.querySelectorAll('.' + c).forEach(x => x.classList.remove('selected', 'active'));
  e.classList.add(c === 'market' ? 'selected' : 'active'); });
const slip = document.querySelector('.SingleBetComponent');
document.querySelectorAll('a.odds').forEach(a => a.onclick = () => setTimeout(() => {
  slip.innerHTML = `<div class="BetItemComponent" data-id="${window.cfg.id || a.id}">${window.cfg.aviso}
   <div class="remove-icon"></div><span class="odds-info">@<span class="odds"> ${window.cfg.odd}</span></span>
   <input class="input-stake stake risk " name="risk"><input class="input-stake stake win " name="win"><span class="min-value">5.00</span><span class="max-value">1,000.00</span>
   <span class="value-max-match">800.00</span></div><button class="place-bet-btn">Place 1 bet</button>`;
  slip.querySelector('.remove-icon').onclick = () => slip.innerHTML = '';
  const enviar = () => { window.envios++; window.valor = slip.querySelector('input').value;
    window.ganho = (slip.querySelector('[name=win]') || {}).value; fetch('http://falso.test/bet-placement/buyV2?uniqueRequestId=1', {method: 'POST'}); };
  slip.querySelector('.place-bet-btn').onclick = () => {
    if (!window.cfg.confirma) return enviar();
    const d = document.createElement('div'); d.className = 'AlertComponent confirm-alert';
    d.innerHTML = '<span class="title">Confirm bets</span><button class="okBtn">OK</button><button class="cancelBtn">Cancel</button>';
    d.querySelector('.okBtn').onclick = () => { d.remove(); enviar(); }; document.body.append(d); };
}, 50));
</script>"""


@pytest.fixture(scope="module")
def nav():
    with sync_playwright() as pw:
        b = pw.chromium.launch()
        yield b
        b.close()


@pytest.fixture
def site(nav):
    ctx = nav.new_context()
    s = PS3838Site(Config(site="ps3838", bookie="PS3838", simulacao=False))
    s.ctx = ctx
    s.page = ctx.new_page()
    s.resposta = {"response": [{"status": "ACCEPTED", "wagerId": 9}]}

    def rota(r):
        if "bet-placement/" in r.request.url:
            r.fulfill(status=200, content_type="application/json", body=json.dumps(s.resposta))
        elif r.request.url == "http://falso.test/":
            r.fulfill(status=200, content_type="text/html", body=PAGINA)
        else:
            r.abort()

    ctx.route("**/*", rota)
    s.page.goto("http://falso.test/")
    yield s
    ctx.close()


def envios(s):
    return s.page.evaluate("window.envios")


def test_numeros_e_minuto():
    assert [numero(x) for x in ("1,234.56 USD", "1.234,56", "980", "1,000", "0.00", ".....", "")] == \
        [1234.56, 1234.56, 980, 1000, 0, None, None]
    assert [minuto(x) for x in ("HT ", "1H 11'", "2H 5'", "2H", "ET 3'")] == [None, 11, 50, 45, 999]


def test_mesma_selecao():
    assert mesma_selecao("7|0|3|4|1|2", "7|0|3|4|0|2.0")
    for outro in ("7|0|3|3|1|2", "8|0|3|4|1|2", "7|1|3|4|1|2", "7|0|3|4|1|2.25", "123", ""):
        assert not mesma_selecao("7|0|3|4|1|2", outro)


def test_resultado_envio():
    assert resultado_envio({"response": [{"status": "ACCEPTED", "wagerId": 9}]}) == ("ACCEPTED", "9")
    assert resultado_envio([{"status": "PROCESSED_WITH_ERROR", "errorCode": "LINE_CHANGED"}]) == ("ERRO", "LINE_CHANGED")
    assert resultado_envio({"x": 1}) == ("", "")


def test_grade(site):
    ls = {ln.lid: ln for ln in site.live_lines()}
    assert set(ls) == {UNDER, ALT}  # sem trancadas, 1º tempo e handicap
    a = ls[UNDER]
    assert (a.home_goals, a.away_goals, a.red_home, a.red_away, a.minute) == (1, 0, 0, 1, None)
    assert (a.ft_line, a.ft_over, a.ft_under, a.is_main_market) == (2.25, 1.934, 1.9, True)
    assert site.read_credit() == 1234.56
    assert linhas_da_grade([{"placar": "", "liga": "", "odds": {}}]) == []


def test_menu_volta_para_matches(site):
    site.page.evaluate("document.querySelectorAll('.market-tab')[1].click()")
    assert site.only_live() is True
    assert site.page.locator(".selected").inner_text() == "Matches"
    assert site.page.locator(".active").inner_text() == "Today"
    assert site.only_live() is False


def test_menu_travado_em_team_totals_da_erro(site):
    site.page.evaluate("window.cfg.travado = true")
    with pytest.raises(RuntimeError, match="Matches"):
        site.only_live()


RECOLHIDO = """() => {
  const m = document.querySelector('.SportMenuItemComponent'), aberto = m.innerHTML, g = document.querySelector('#oddspage');
  g.insertAdjacentHTML('afterbegin', '<div class="title">SOCCER EARLY TEAM TOTALS</div>');
  m.innerHTML = '<div class="SportMenuItemInfoComponent">Soccer</div>';
  m.firstChild.onclick = () => { if (window.cfg.travado) return;
    m.innerHTML = aberto; g.querySelector('.title').innerText = 'SOCCER LIVE MATCHES';
    m.querySelectorAll('.market').forEach(e => e.classList.toggle('selected', e.dataset.id === '1|0')); };
}"""


def _espera_curta(site, monkeypatch):
    espera = site.page.wait_for_selector
    monkeypatch.setattr(site.page, "wait_for_selector", lambda s, **k: espera(s, **{**k, "timeout": 200}))


def test_menu_recolhido_em_team_totals_volta_sozinho(site, monkeypatch):
    """Caso real de 30/12/2026: título em Early Team Totals e nenhum item de mercado no menu."""
    _espera_curta(site, monkeypatch)
    site.page.evaluate(RECOLHIDO)
    assert site.only_live() is True
    assert site.page.locator(".selected").inner_text() == "Matches"
    assert site.only_live() is False


def test_menu_recolhido_que_nao_abre_da_erro(site, monkeypatch):
    _espera_curta(site, monkeypatch)
    site.page.evaluate(RECOLHIDO)
    site.page.evaluate("window.cfg.travado = true")
    with pytest.raises(RuntimeError, match="TEAM TOTALS"):
        site.only_live()


def test_segunda_aba_volta_para_matches_mesmo_com_falha(site, monkeypatch):
    site.cfg.ps_url, voltou = "http://falso.test/", []
    original = site._ir_para_matches
    monkeypatch.setattr(site, "_ir_para_matches", lambda p, **k: (original(p, **k), voltou.append(p.evaluate(ATIVO_JS))))
    monkeypatch.setattr("bot.ps3838.odds_do_intervalo", lambda *a: 1 / 0)
    with pytest.raises(ZeroDivisionError):
        site.odds_secao({"team_totals": []})
    assert voltou == ["1|0"] and len(site.ctx.pages) == 1


@pytest.mark.parametrize("b365, ps", [
    (("Plymouth", "Milton Keynes Dons"), ("Plymouth Argyle", "MK Dons")),
    (("Al-Bukayriyah FC", "Al Najma"), ("Al Bukiryah", "Al-Najma")),
    (("Al Wahda Mecca", "Jeddah Club"), ("Al-Wehda Mecca", "Jeddah Club"))])
def test_nomes_que_nao_casavam(tmp_path, b365, ps):
    (tmp_path / "a.json").write_text('{"Plymouth": "Plymouth Argyle"}', encoding="utf-8")
    c = Casador(tmp_path / "a.json", tmp_path / "p.json")
    jogo = type("P", (), {"home": ps[0], "away": ps[1], "home_goals": 1, "away_goals": 0})()
    assert c.casar({"home": b365[0], "away": b365[1], "gH": 1, "gA": 0}, [jogo]) == (jogo, "ok")


def test_sem_menu_avisa(site, capsys, monkeypatch):
    site.page.evaluate("document.querySelector('.SportMenuItemComponent').remove()")
    espera = site.page.wait_for_selector
    monkeypatch.setattr(site.page, "wait_for_selector", lambda s, **k: espera(s, **{**k, "timeout": 200}))
    assert site.only_live() is False
    assert "não achei o menu" in capsys.readouterr().out


def test_saldo_nos_dois_desenhos(site):
    por = lambda h: site.page.evaluate("(h) => document.querySelector('.AccountInfoComponent').innerHTML = h", h)  # noqa: E731
    por('<div class="dropdown-wrapper balance"><div class="balance-visible"><span>50.25 <span>USD</span></span></div></div>')
    assert site._logado() and site.read_credit() == 50.25
    por("""<div class="balance"><span class="total"><span class="hiddenNumber">.....</span><span>234.56</span></span>
        <i class="icon-eye-blind" onclick="this.className='icon-eye'; this.previousElementSibling.innerHTML='1,234.56'">o</i></div>""")
    assert site.read_credit() == 1234.56  # oculto: mostra e lê o valor inteiro, nunca só o final


def test_logado_nao_pede_login_e_vai_para_matches(site):
    site.cfg.ps_url = "http://falso.test/"
    site.ensure_logged_in(wait_manual_s=1)
    assert site.page.locator(".selected").inner_text() == "Matches"


def test_visitante_nao_usa_odds(site):
    site.page.evaluate("document.querySelector('.AccountInfoComponent').remove()")
    with pytest.raises(RuntimeError):
        site.live_lines()


def test_cupom_le_e_fecha(site):
    b = site.open_under_slip(UNDER)["books"][0]
    assert (b["price"], b["min"], b["max"], b["line"]) == (1.9, 5, 800, "2.25")
    site.close_slip()
    assert site._cupom() == [] and envios(site) == 0


def test_cupom_com_selecao_errada(site):
    site.page.evaluate("window.cfg.id = '77|0|3|3|0|2.25'")
    with pytest.raises(RuntimeError, match="diferente"):
        site.open_under_slip(UNDER)


@pytest.mark.parametrize("confirma", [False, True])
def test_envio_aceito(site, confirma):
    site.page.evaluate("(c) => window.cfg.confirma = c", confirma)
    site.open_under_slip(UNDER)
    assert site.place_open_slip(12.5, 1.9) == {"error": "", "messages": ["aceita #9"]}
    assert envios(site) == 1
    assert site.page.evaluate("[window.valor, window.ganho]") == ["12.50", ""]  # o valor vai no risco, não no ganho


def test_formato_com_um_campo_so(site):
    site.open_under_slip(UNDER)
    site.page.evaluate("""() => { document.querySelector('[name=win]').remove();
        const v = document.querySelector('[name=risk]'); v.name = 'stake'; }""")
    assert site.place_open_slip(10, 1.9)["error"] == ""
    assert site.page.input_value("[name=stake]") == "10.00"


def test_saldo_insuficiente_e_recusa_clara(site):
    site.resposta = {"errorCode": "INSUFFICIENT_FUNDS", "response": []}
    site.open_under_slip(UNDER)
    assert site.place_open_slip(10, 1.9)["error"] == "aposta recusada: INSUFFICIENT_FUNDS"


def test_aviso_aberto_impede_envio(site):
    site.open_under_slip(UNDER)
    site.page.evaluate("document.body.insertAdjacentHTML('beforeend', '<div class=AlertComponent>Promo</div>')")
    assert "aviso aberto" in site.place_open_slip(10, 1.9)["error"] and envios(site) == 0


def test_nao_envia_com_odd_pior_nem_em_simulacao(site):
    site.open_under_slip(UNDER)
    assert "odds" in site.place_open_slip(10, 1.95)["error"]
    site.cfg.simulacao = True
    with pytest.raises(AssertionError):
        site.place_open_slip(10, 1.9)
    assert envios(site) == 0


@pytest.mark.parametrize("corpo", [{"odds": "price changed"}, []])
def test_resultado_incerto_nao_repete(site, corpo):
    """O main repete o envio se o erro tiver odds/price/changed: resultado incerto nunca pode ter."""
    site.resposta = corpo
    site.page.evaluate("window.cfg.aviso = '<div class=\"BetItemError warning odds-change\">Odds changed</div>'")
    site.open_under_slip(UNDER)
    e = site.place_open_slip(10, 1.9)["error"].lower()
    assert "confira" in e and not any(w in e for w in ("odds", "price", "changed"))


class _Estado:
    def apostado_hoje(self):
        return 0


def _candidato(site):
    st = {"gH": 1, "gA": 0, "cH": 2, "cA": 2, "daH": 20, "daA": 18, "sH": 3, "sA": 2, "W": 0.1, "gl_0": 2.5}
    ln = next(x for x in site.live_lines() if x.lid == UNDER)
    return type("C", (), {"key": "jogo", "st": st, "line": ln, "idx": calc_index(st, ln.ft_line, ln.ft_under)})()


def test_main_simulado_nao_envia(site):
    site.cfg.simulacao, site.cfg.minimo_indice_para_publicar = True, -9
    r = m.apostar(site, _candidato(site), site.cfg, 1000, _Estado())
    assert r["simulado"] and r["odds"] == 1.9 and r["valor"] >= 5
    assert envios(site) == 0


def test_main_incerto_envia_uma_vez(site):
    site.cfg.minimo_indice_para_publicar, site.resposta = -9, {"odds": 1}
    with pytest.raises(RuntimeError, match="confira"):
        m.apostar(site, _candidato(site), site.cfg, 1000, _Estado())
    assert envios(site) == 1


def test_main_odd_mudou_tenta_de_novo(site):
    site.cfg.minimo_indice_para_publicar = -9
    site.resposta = [{"status": "PROCESSED_WITH_ERROR", "errorCode": "LINE_CHANGED"}]
    with pytest.raises(RuntimeError, match="LINE_CHANGED"):
        m.apostar(site, _candidato(site), site.cfg, 1000, _Estado())
    assert envios(site) == 3


# ---------- odds do intervalo no MySQL ----------
# ids copiados de um jogo real no intervalo (29/12/2026)
JOGO_HT = {"evento": "5", "home": "A", "away": "B", "liga": "L", "placar": "1-0", "vh": 0, "va": 1, "odds": [
    ["5|0|2|0|0|0.25", "1.990"], ["5|0|2|1|0|-0.25", "1.854"], ["5|0|2|0|1|0", "2.730"], ["5|0|2|1|1|0", "1.476"],
    ["5|0|3|3|0|2.25", "1.751"], ["5|0|3|4|0|2.25", "2.090"], ["5|0|3|3|1|2", "1.408"],
    ["5|1|3|3|0|1", "1.9"], ["5|1|3|4|0|1", "1.9"], ["5|0|1|0|0|0", "1.684"]]}


def test_odds_do_intervalo():
    r = {(o["mercado"], o["principal"], o["linha"]): (o["odd1"], o["odd2"]) for o in odds_do_intervalo([JOGO_HT])}
    # fora: Over 2 sem o par, 1º tempo e 1x2
    assert r == {("handicap", 1, 0.25): (1.99, 1.854), ("handicap", 0, 0): (2.73, 1.476), ("gols", 1, 2.25): (1.751, 2.09)}


def test_so_le_jogo_no_intervalo(site):
    r = site.odds_intervalo()
    assert [(o["mercado"], o["linha"], o["odd1"], o["odd2"]) for o in r] == \
        [("gols", 2.25, 1.934, 1.9), ("gols", 2.5, 2.32, 1.617)]
    assert (r[0]["evento_id"], r[0]["gh"], r[0]["ga"], r[0]["vh"], r[0]["va"]) == (77, 1, 0, 0, 1)
    site.page.evaluate("document.querySelector('.liveInfo').innerText = \"2H 1'\"")
    assert site.odds_intervalo() == []


class _Banco:
    """Conexão falsa que guarda o que foi enviado; falha nas primeiras `falhas` conexões."""
    def __init__(self, falhas=0):
        self.falhas, self.sql, self.linhas, self.commits = falhas, [], [], 0

    def conectar(self):
        if self.falhas:
            self.falhas -= 1
            raise OSError("fora do ar")
        return self

    cursor = lambda self: self  # noqa: E731
    __enter__ = lambda self: self  # noqa: E731
    __exit__ = lambda self, *a: None  # noqa: E731
    close = lambda self: None  # noqa: E731

    def execute(self, sql, args=None):
        self.sql.append(sql)

    def executemany(self, sql, linhas):
        assert all(sql.count("%s") == len(x) for x in linhas)
        self.linhas += [(sql.split("`")[1], *x) for x in linhas]

    def commit(self):
        self.commits += 1


def test_gravador_grava_e_tenta_de_novo(monkeypatch):
    monkeypatch.setattr(odds_db, "ESPERA_MIN_S", 0.05)
    b = _Banco(falhas=2)
    g = odds_db.GravadorOdds(b.conectar)
    g.adicionar(odds_do_intervalo([JOGO_HT]), quando=0)
    fim = time.time() + 5
    while not b.commits and time.time() < fim:
        time.sleep(0.02)
    g.fechar()
    assert not g._t.is_alive() and b.commits == 1 and sum("CREATE TABLE" in x for x in b.sql) == 6
    assert b.linhas[0] == ("jogos_ps3838", 5, "1970-01-01 00:00:00", "L", "A", "B", 1, 0, 0, 1, None, None)
    assert ("odds_ht_gl_ps3838", 5, "1970-01-01 00:00:00", 2.25, 1, 1.751, 2.09) in b.linhas
    assert len(b.linhas) == 4


def test_grava_a_cada_3_minutos_por_jogo():
    g = odds_db.GravadorOdds(_Banco().conectar)
    odds = odds_do_intervalo([JOGO_HT])
    # ciclos de ~30 s durante 15 min
    vezes = [t for t in range(0, 900, 30) if g.adicionar(odds, quando=1000 + t + (t % 60) / 30)]
    assert vezes == [0, 180, 360, 540, 720]
    outro = [{**o, "evento_id": 6} for o in odds]
    assert g.adicionar(odds + outro, quando=1000 + 750) == outro  # cada jogo tem o seu relógio
    g.fechar()


# ids e formatos copiados do site (29/12/2026): em corners o jogo tem outro id e o placar é o de escanteios
JOGO_TT = {**JOGO_HT, "odds": [["5|0|4|5|0|3.5", "1.495"], ["5|0|4|6|0|3.5", "2.600"],
                               ["5|0|5|7|1|0.5", "1.680"], ["5|0|5|8|1|0.5", "2.180"], ["5|0|3|3|0|2", "1.9"], ["5|0|3|4|0|2", "1.9"]]}
JOGO_ESC = {**JOGO_HT, "evento": "9", "liga": "L Corners", "placar": "2-4", "odds": [
    ["9|0|2|0|0|-3.5", "2.020"], ["9|0|2|1|0|3.5", "1.775"], ["9|0|3|3|0|8.5", "2.010"], ["9|0|3|4|0|8.5", "1.806"]]}


def test_team_totals_e_corners():
    jogos = odds_do_intervalo([JOGO_HT])
    tt = juntar_ao_jogo(odds_do_intervalo([JOGO_TT], "team_totals"), jogos, "team_totals")
    assert [(o["mercado"], o["time"], o["principal"], o["linha"], o["odd1"], o["odd2"]) for o in tt] == \
        [("gols_time", "H", 1, 3.5, 1.495, 2.6), ("gols_time", "A", 0, 0.5, 1.68, 2.18)]
    esc = juntar_ao_jogo(odds_do_intervalo([JOGO_ESC], "corners"), jogos, "corners")
    assert [(o["mercado"], o["linha"], o["odd1"], o["odd2"]) for o in esc] == \
        [("escanteios_handicap", -3.5, 2.02, 1.775), ("escanteios", 8.5, 2.01, 1.806)]
    assert all((o["evento_id"], o["liga"], o["gh"], o["ga"], o["ch"], o["ca"]) == (5, "L", 1, 0, 2, 4) for o in esc)
    # uma seção não aceita a grade da outra (o site troca o título antes das odds)
    assert odds_do_intervalo([JOGO_HT], "corners") == odds_do_intervalo([JOGO_HT], "team_totals") == []
    assert odds_do_intervalo([JOGO_ESC]) == []
    assert juntar_ao_jogo(esc, [{**jogos[0], "home": "Outro"}], "corners") == []


def test_grava_secoes_com_lado_e_escanteios():
    b, jogos = _Banco(), odds_do_intervalo([JOGO_HT])
    g = odds_db.GravadorOdds(b.conectar)
    g.adicionar_secoes({"team_totals": jogos[:1], "corners": jogos[:1]}, {
        "team_totals": juntar_ao_jogo(odds_do_intervalo([JOGO_TT], "team_totals"), jogos, "team_totals"),
        "corners": juntar_ao_jogo(odds_do_intervalo([JOGO_ESC], "corners"), jogos, "corners")}, quando=0)
    g.fechar()
    t = "1970-01-01 00:00:00"
    assert b.linhas == [("jogos_ps3838", 5, t, "L", "A", "B", 1, 0, 0, 1, 2, 4),
                        ("odds_ht_tt_ps3838", 5, t, 3.5, 1, 1.495, 2.6, "H"), ("odds_ht_tt_ps3838", 5, t, 0.5, 0, 1.68, 2.18, "A"),
                        ("odds_ht_esc_gl_ps3838", 5, t, 8.5, 1, 2.01, 1.806), ("odds_ht_esc_ah_ps3838", 5, t, -3.5, 1, 2.02, 1.775)]


def test_secoes_uma_vez_por_jogo_e_no_maximo_3_tentativas():
    g = odds_db.GravadorOdds(_Banco().conectar)
    jogos = odds_do_intervalo([JOGO_HT])
    tt = juntar_ao_jogo(odds_do_intervalo([JOGO_TT], "team_totals"), jogos, "team_totals")
    pedidos = []
    for t in range(1000, 1900, 30):  # corners nunca aparece
        p = g.secoes_pendentes(jogos, quando=t)
        if p:
            pedidos.append((t - 1000, sorted(p)))
            g.adicionar_secoes(p, {"team_totals": tt} if "team_totals" in p else {}, quando=t)
    assert pedidos == [(0, ["corners", "team_totals"]), (120, ["corners"]), (240, ["corners"])]
    assert g.secoes_pendentes([], quando=5000) == {}
    g.fechar()


def test_secao_em_outra_aba_nao_mexe_na_das_apostas(site):
    site.cfg.ps_url = "http://falso.test/"
    site.only_live()
    antes = site.page.evaluate("window.marca = 1; document.querySelector('.selected').innerText")
    r = site.odds_secao({s: site.odds_intervalo() for s in ("team_totals", "corners")})
    assert [(o["evento_id"], o["time"], o["linha"], o["odd1"], o["odd2"]) for o in r["team_totals"]] == [(77, "H", 1.5, 1.7, 2.1)]
    assert r["corners"] == []  # o site falso não oferece Corners
    assert len(site.ctx.pages) == 1 and envios(site) == 0
    assert site.page.evaluate("[window.marca, document.querySelector('.selected').innerText]") == [1, antes]


def test_falha_na_secao_nao_derruba_o_ciclo(site, monkeypatch, capsys):
    g = odds_db.GravadorOdds(_Banco().conectar)
    monkeypatch.setattr(site, "odds_secao", lambda p: 1 / 0)
    m.gravar_odds_intervalo(site, g)
    assert "AVISO" in capsys.readouterr().out
    assert g.secoes_pendentes(site.odds_intervalo()) == {}  # não tenta de novo no ciclo seguinte
    g.fechar()


def test_sem_credenciais_fica_desligado(monkeypatch, capsys):
    for n in ("MYSQL_HOST", "MYSQL_USER", "MYSQL_PASS"):
        monkeypatch.delenv(n, raising=False)
    assert odds_db.GravadorOdds.do_ambiente() is None
    assert "DESLIGADA" in capsys.readouterr().out


def test_falha_na_leitura_nao_derruba_o_ciclo(site):
    site.page.evaluate("document.querySelector('.AccountInfoComponent').remove()")
    m.gravar_odds_intervalo(site, object())  # sem login: só avisa
