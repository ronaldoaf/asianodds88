"""Controle do site ps3838.com via Playwright, com a mesma interface de AsianOddsSite.

Mapa da interface (dez/2026, visão "compact" em inglês):
  Página:  https://www.ps3838.com/en/sports/soccer  (jogos ao vivo no bloco .odds-container-live)
  Menu:    .SportMenuItemComponent.sp29 .market[data-id] ("1|0" = Matches, "100|0" = Team Totals, "1|1" = 1st Half);
           a opção ativa tem a classe "selected" e define o que aparece na grade
  Login:   #loginId, #pass, .LoginComponent button[type=submit] no topo da própria página
  Jogo:    <table class="events" id="e<EVENTO>">; nomes em [data-home-team]/[data-away-team]/[data-league-name],
           placar em .live-score, relógio em .liveInfo ("1H 11'", "HT", "2H 5'"), vermelhos em i.redCard
  Odd:     <a class="odds" id="EVENTO|PERIODO|MERCADO|LADO|ALT|LINHA">
           período 0 = jogo todo, mercado 3 = gols, lado 3 = Over / 4 = Under, ALT 1 = linha alternativa
  Cupom:   .SingleBetComponent .BetItemComponent[data-id="EVENTO|PERIODO|MERCADO|LADO|ALT|LINHA"]
           .odds-info .odds (odd), .min-value/.max-value (limites), .value-max-match (limite no jogo),
           em odds decimais há dois campos: input.stake[name=risk] (valor apostado) e [name=win] (ganho);
           nos outros formatos, só input.stake[name=stake]; .place-bet-btn (enviar), .BetItemError (avisos)
  Avisos:  .AlertComponent (.title, .alert-message, .okBtn); "Confirm bets" aparece se a conta pede confirmação
  Envio:   POST bet-placement/buy...; a resposta traz status ACCEPTED, PENDING_ACCEPTANCE ou PROCESSED_WITH_ERROR.
           O resultado é lido dela, e não só da tela: um aviso antigo de odd no cupom não prova que a aposta falhou.

A conta não tem acesso à API oficial (NO_API_ACCESS), por isso o bot usa a tela. Ele não tenta esconder que é
automatizado nem contornar verificações: se o site pedir código ou recusar o login, quem entra é o usuário.
"""
import json
import re
import time
from typing import List, Optional

from playwright.sync_api import BrowserContext, Page, TimeoutError as PWTimeout, sync_playwright

from .config import Config
from .models import Line, parse_odd

HOOK_JS = """(() => {
  if (window.__psBot || window.top !== window) return;
  window.__psBot = { lastMut: Date.now() };
  const ligar = () => new MutationObserver((ms) => {
    for (const m of ms) {
      const e = m.target.nodeType === 1 ? m.target : m.target.parentElement;
      if (e && e.closest && e.closest('#oddspage')) { window.__psBot.lastMut = Date.now(); return; }
    }
  }).observe(document.documentElement, { childList: true, subtree: true, characterData: true });
  if (document.documentElement) ligar(); else document.addEventListener('DOMContentLoaded', ligar);
})();"""

MERCADO_MATCHES = "1|0"
ALERTA = ".AlertComponent:visible"
LOGADO = ".AccountInfoComponent"   # topo da página com usuário e saldo; só existe depois do login

# deixa o futebol em Today > Matches; devolve o que clicou ('' se já estava certo)
MENU_JS = """(id) => {
  const it = [...document.querySelectorAll('.SportMenuItemComponent.sp29')].find(e => e.querySelector('.market[data-id]'));
  if (!it) return '';
  const hoje = [...it.querySelectorAll('.market-tab')].find(e => /^(today|hoje)$/i.test(e.innerText.trim()));
  if (hoje && !hoje.classList.contains('active')) { hoje.click(); return 'Today'; }
  const m = it.querySelector(`.market[data-id="${id}"]`);
  if (m && !m.classList.contains('selected')) { m.click(); return 'Matches'; }
  return '';
}"""

# clica no título "Soccer" do menu: abre o futebol já em Today > Matches, mesmo se o menu dele estiver recolhido
# (sem os itens Matches / Team Totals). Conferido no site em 30/12/2026.
FUTEBOL_JS = """() => {
  const e = ['.SportNoLiveTabContentComponent ', '.SportLiveTabContentComponent ', '']
    .map(s => document.querySelector(s + '.SportMenuItemComponent.sp29 .SportMenuItemInfoComponent')).find(x => x);
  if (e) e.click();
  return !!e;
}"""

TITULO_JS = "() => (document.querySelector('#oddspage .title') || {}).innerText || ''"
OUTRA_SECAO = re.compile(r"team totals|corners|bookings|1st half", re.I)  # títulos de grades sem os gols do jogo todo

# mercado ativo no menu de futebol, ou null se o menu não está na tela
ATIVO_JS = """() => { const m = document.querySelector('.SportMenuItemComponent.sp29 .market.selected');
  return m ? m.dataset.id : null; }"""

# o que está na tela, para achar diferenças entre a conta logada e a visão de visitante (sem dados da conta)
DIAG_JS = """() => JSON.stringify({ caminho: location.pathname,
  visao: localStorage.getItem('view'), titulo: ((document.querySelector('#oddspage .title') || {}).innerText || ''),
  futebol: [...document.querySelectorAll('.SportMenuItemComponent.sp29')]
    .map(e => e.className + ' < ' + e.parentElement.className + ': ' + e.textContent.trim().slice(0, 40)).slice(0, 6),
  itens: [...document.querySelectorAll('div, a, li, span, button')]
    .filter(e => !e.childElementCount && /^(matches|team totals)$/i.test(e.textContent.trim())).slice(0, 6)
    .map(e => [e, e.parentElement, e.parentElement.parentElement]
      .map(x => x.tagName + '.' + x.className + (x.dataset.id ? '[' + x.dataset.id + ']' : '')).join(' < ')) })"""

# uma linha por par Over/Under do jogo todo, de cada jogo ao vivo
GRADE_JS = """() => {
  const out = [];
  for (const t of document.querySelectorAll('.odds-container-live table.events')) {
    const n = t.querySelector('[data-home-team]');
    if (!n) continue;
    const txt = (s) => ((t.querySelector(s) || {}).innerText || '').trim();
    const nomes = n.querySelectorAll('.team-name-container > span');
    const verm = (e) => { const c = e && e.querySelector('i.redCard'); return c ? parseInt(c.innerText) || 1 : 0; };
    const odds = {};
    for (const a of t.querySelectorAll('a.odds[id]')) {
      const p = a.id.split('|');
      if (p.length !== 6 || p[1] !== '0' || p[2] !== '3') continue;
      const cadeado = a.parentElement && a.parentElement.querySelector('.style-lock');
      if (cadeado && !cadeado.classList.contains('lock-hidden')) continue;
      const k = p[4] + '|' + p[5];
      odds[k] = odds[k] || {};
      odds[k][p[3] === '3' ? 'over' : 'under'] = { id: a.id, odd: ((a.querySelector('span') || {}).innerText || '').trim() };
    }
    out.push({ evento: t.id.replace(/^e/, ''), home: n.dataset.homeTeam.trim(), away: n.dataset.awayTeam.trim(),
               liga: n.dataset.leagueName || '', placar: txt('.live-score'), relogio: txt('.liveInfo'),
               vh: verm(nomes[0]), va: verm(nomes[1]), odds });
  }
  return out;
}"""

# odds do jogo todo de cada jogo no intervalo: gols (mercado 3) e handicap (mercado 2), linhas principais e alternativas
INTERVALO_JS = """() => {
  const out = [];
  for (const t of document.querySelectorAll('.odds-container-live table.events')) {
    const n = t.querySelector('[data-home-team]');
    const txt = (s) => ((t.querySelector(s) || {}).innerText || '').trim();
    if (!n || txt('.liveInfo').toUpperCase() !== 'HT') continue;
    const nomes = n.querySelectorAll('.team-name-container > span');
    const verm = (e) => { const c = e && e.querySelector('i.redCard'); return c ? parseInt(c.innerText) || 1 : 0; };
    const odds = [];
    for (const a of t.querySelectorAll('a.odds[id]')) {
      const c = a.parentElement && a.parentElement.querySelector('.style-lock');
      if (c && !c.classList.contains('lock-hidden')) continue;
      odds.push([a.id, ((a.querySelector('span') || {}).innerText || '').trim()]);
    }
    out.push({ evento: t.id.replace(/^e/, ''), home: n.dataset.homeTeam.trim(), away: n.dataset.awayTeam.trim(),
               liga: n.dataset.leagueName || '', placar: txt('.live-score'), vh: verm(nomes[0]), va: verm(nomes[1]), odds });
  }
  return out;
}"""

CUPOM_JS = """() => {
  const its = [...document.querySelectorAll('.SingleBetComponent .BetItemComponent')];
  const t = (e, s) => ((e.querySelector(s) || {}).innerText || '').trim();
  return its.map(e => ({
    id: e.dataset.id || '', odd: t(e, '.odds-info .odds'), min: t(e, '.min-value'), max: t(e, '.max-value'),
    max_jogo: t(e, '.value-max-match'), erro: t(e, '.BetItemError'),
    aceita: !!e.querySelector('.BetAcceptedHeader'), pendente: !!e.querySelector('.pending-acceptance'),
    texto: t(e, '.selection'), jogo: t(e, '.bet-event'), placar: t(e, '.score'),
  }));
}"""


def numero(s: Optional[str]) -> Optional[float]:
    """"1,234.56", "1.234,56" ou "980" -> float. O último separador é o decimal se vier seguido de 1 ou 2 dígitos."""
    m = re.search(r"\d[\d.,]*", s or "")
    if not m:
        return None
    t = m.group(0).rstrip(".,")
    d = re.search(r"[.,](\d{1,2})$", t)
    inteiro = re.sub(r"[.,]", "", t[:d.start()] if d else t)
    return float(f"{inteiro}.{d.group(1)}" if d else inteiro)


def minuto(relogio: str) -> Optional[int]:
    """Mesma escala do game_minute da AsianOdds: 2º tempo = 45 + minuto; intervalo = None."""
    r = (relogio or "").strip().upper()
    m = re.match(r"([12])H\D*(\d+)?", r)
    if m:
        return (45 if m.group(1) == "2" else 0) + int(m.group(2) or 0)
    if r.startswith(("ET", "OT", "PEN")):
        return 999  # prorrogação/pênaltis: descartado por minuto_alto
    return None


def linhas_da_grade(jogos: List[dict]) -> List[Line]:
    out = []
    for j in jogos:
        m = re.match(r"\s*(\d+)\s*-\s*(\d+)", j["placar"])
        if not m or re.search(r"corner|booking", j["liga"], re.I):
            continue  # sem placar não dá para conferir com as stats
        for k, par in j["odds"].items():
            over, under = par.get("over"), par.get("under")
            if not over or not under:
                continue
            raw = k.split("|")[1]
            out.append(Line(
                lid=under["id"], match_id=j["evento"], league=j["liga"], home=j["home"], away=j["away"],
                home_goals=int(m.group(1)), away_goals=int(m.group(2)), red_home=j["vh"], red_away=j["va"],
                minute=minuto(j["relogio"]), ft_line=float(raw), ft_line_raw=raw,
                ft_over=parse_odd(over["odd"]), ft_under=parse_odd(under["odd"])))
    return out


# seção -> {(mercado do site, lado do site): (mercado gravado, lado do par, time)}
LADOS = {
    "matches": {("3", "3"): ("gols", 0, ""), ("3", "4"): ("gols", 1, ""),
                ("2", "0"): ("handicap", 0, ""), ("2", "1"): ("handicap", 1, "")},
    "team_totals": {("4", "5"): ("gols_time", 0, "H"), ("4", "6"): ("gols_time", 1, "H"),
                    ("5", "7"): ("gols_time", 0, "A"), ("5", "8"): ("gols_time", 1, "A")},
    "corners": {("3", "3"): ("escanteios", 0, ""), ("3", "4"): ("escanteios", 1, ""),
                ("2", "0"): ("escanteios_handicap", 0, ""), ("2", "1"): ("escanteios_handicap", 1, "")},
}
# seções lidas em uma aba à parte: id no menu e o que prova que a grade já trocou (o título troca antes das odds)
SECOES = {
    "team_totals": ("100|0", """() => !!document.querySelector(
        '.odds-container-live a.odds[id*="|0|4|5|"], .odds-container-live a.odds[id*="|0|5|7|"]')"""),
    "corners": ("106|0", """() => [...document.querySelectorAll('.odds-container-live [data-league-name]')]
        .some(e => /corners/i.test(e.dataset.leagueName))"""),
}


def odds_do_intervalo(jogos: List[dict], secao: str = "matches") -> List[dict]:
    """Uma entrada por linha com os dois lados abertos. No handicap, linha = handicap do mandante: o site guarda
    no id a linha de cada lado (mandante -0.25 / visitante 0.25), então a do visitante é invertida para formar o par.
    Em corners, o id do jogo é outro e o placar (gh, ga) é o de escanteios: ver juntar_ao_jogo."""
    out = []
    for j in jogos:
        m = re.match(r"\s*(\d+)\s*-\s*(\d+)", j["placar"])
        if not m or re.search(r"booking", j["liga"], re.I) or bool(re.search(r"corner", j["liga"], re.I)) != (secao == "corners"):
            continue
        pares: dict = {}
        for id_, odd in j["odds"]:
            p = id_.split("|")
            if len(p) != 6 or p[0] != j["evento"] or p[1] != "0" or not parse_odd(odd) or (p[2], p[3]) not in LADOS[secao]:
                continue
            mercado, lado, time_ = LADOS[secao][p[2], p[3]]
            linha = float(p[5]) * (-1 if lado and "handicap" in mercado else 1) + 0.0  # + 0.0 evita -0.0
            pares.setdefault((mercado, time_, p[4], linha), {})[lado] = parse_odd(odd)
        for (mercado, time_, alt, linha), lados in pares.items():
            if len(lados) == 2:
                out.append({"evento_id": int(j["evento"]), "liga": j["liga"], "home": j["home"], "away": j["away"],
                            "gh": int(m.group(1)), "ga": int(m.group(2)), "vh": j["vh"], "va": j["va"],
                            "mercado": mercado, "time": time_, "principal": int(alt == "0"), "linha": linha,
                            "odd1": lados[0], "odd2": lados[1]})
    return out


def juntar_ao_jogo(odds: List[dict], jogos: List[dict], secao: str) -> List[dict]:
    """Troca os dados de cada odd de uma seção pelos do mesmo jogo em Matches (mesmos times e liga), guardando os
    escanteios em ch/ca. Descarta o que não for de um dos jogos pedidos."""
    chave = lambda o: (o["home"], o["away"], re.sub(r"\s*corners\s*$", "", o["liga"], flags=re.I))  # noqa: E731
    por_nome = {chave(j): j for j in jogos}
    out = []
    for o in odds:
        j = por_nome.get(chave(o))
        if j:
            esc = {"ch": o["gh"], "ca": o["ga"]} if secao == "corners" else {}
            out.append({**o, **{k: j[k] for k in ("evento_id", "liga", "gh", "ga", "vh", "va")}, **esc})
    return out


def mesma_selecao(id_grade: str, id_cupom: str) -> bool:
    """Evento, período, mercado, lado e linha iguais (o marcador ALT não muda a aposta)."""
    a, b = id_grade.split("|"), id_cupom.split("|")
    try:
        return len(a) == len(b) == 6 and a[:4] == b[:4] and float(a[5]) == float(b[5])
    except ValueError:
        return False


def resultado_envio(corpo) -> tuple:
    """Lê a resposta do bet-placement -> (status, detalhe). status: ACCEPTED, PENDING_ACCEPTANCE, ERRO ou ''."""
    achados = []

    def anda(o):
        if isinstance(o, dict):
            if isinstance(o.get("status"), str):
                achados.append(o)
            for v in o.values():
                anda(v)
        elif isinstance(o, list):
            for v in o:
                anda(v)

    anda(corpo)
    for st in ("ACCEPTED", "PENDING_ACCEPTANCE"):  # na dúvida, vale o que indica que a aposta existe
        for o in achados:
            if o["status"].upper() == st:
                return st, str(o.get("wagerId") or o.get("betId") or "")
    for o in achados:
        if o["status"].upper() == "PROCESSED_WITH_ERROR":
            return "ERRO", str(o.get("errorCode") or "sem código")
    if isinstance(corpo, dict) and corpo.get("errorCode"):  # recusa geral, ex.: INSUFFICIENT_FUNDS
        return "ERRO", str(corpo["errorCode"])
    return "", ""


class PS3838Site:
    def __init__(self, cfg: Config):
        self.cfg = cfg
        self._pw = None
        self.ctx: Optional[BrowserContext] = None
        self.page: Optional[Page] = None
        self._login_auto_falhou = False

    # ---------- sessão ----------
    def start(self) -> None:
        self._pw = sync_playwright().start()
        try:
            self.ctx = self._pw.chromium.launch_persistent_context(
                self.cfg.profile_dir, headless=self.cfg.headless, viewport={"width": 1500, "height": 900})
        except Exception as e:
            self._pw.stop()
            raise SystemExit(f"Não consegui abrir o navegador com o perfil '{self.cfg.profile_dir}'. Se o bot da "
                             f"AsianOdds ainda estiver rodando, feche-o antes.\n{str(e).splitlines()[0]}")
        self.ctx.add_init_script(HOOK_JS)
        self.page = self.ctx.pages[0] if self.ctx.pages else self.ctx.new_page()
        self._abrir()

    def stop(self) -> None:
        if self.ctx:
            try:
                self.ctx.close()
            except Exception:
                pass  # a janela já foi fechada pelo usuário
        if self._pw:
            self._pw.stop()

    def _abrir(self) -> None:
        self.page.goto(self.cfg.ps_url, wait_until="domcontentloaded", timeout=60000)
        self.ensure_logged_in()

    def _logado(self) -> bool:
        return self.page.locator(LOGADO).count() > 0

    def _espera_logado(self, segundos: float) -> bool:
        try:
            self.page.wait_for_selector(LOGADO, state="attached", timeout=segundos * 1000)
            return True
        except PWTimeout:
            return False

    def ensure_logged_in(self, wait_manual_s: int = 300) -> None:
        p = self.page
        p.wait_for_selector(f"{LOGADO}, #loginId", state="attached", timeout=60000)
        if not self._logado():
            # Uma única tentativa automática por execução: repetir login recusado pode bloquear a conta.
            if self.cfg.user and self.cfg.password and not self._login_auto_falhou:
                p.fill("#loginId", self.cfg.user)
                p.fill("#pass", self.cfg.password)
                p.click(".LoginComponent button[type=submit]")
                self._login_auto_falhou = not self._espera_logado(30)
            if not self._logado():
                print(f"Faça o login no PS3838 manualmente na janela do navegador (até {wait_manual_s}s)...")
                if not self._espera_logado(wait_manual_s):
                    raise RuntimeError("PS3838 sem login")
            self._login_auto_falhou = False
            p.goto(self.cfg.ps_url, wait_until="domcontentloaded", timeout=60000)
        try:
            self.only_live()  # logo ao abrir, antes de esperar os jogos
        except RuntimeError as e:
            print("AVISO:", e)  # cada ciclo confere de novo e não aposta enquanto não estiver certo
        try:
            p.wait_for_selector(".odds-container-live table.events", state="attached", timeout=30000)
        except PWTimeout:
            print("Aviso: nenhum jogo ao vivo na grade em 30 s; seguindo.")

    def reload(self) -> None:
        self._abrir()

    def only_live(self) -> bool:
        """Garante futebol > Today > Matches (o site pode abrir em outro mercado, como Team Totals).
        Roda a cada ciclo; a leitura da grade já se limita ao bloco ao vivo. True se mudou algo."""
        return self._ir_para_matches(self.page)

    def _ir_para_matches(self, p: Page, espera_ms: int = 2500) -> bool:
        """Se o menu de futebol estiver recolhido ou a grade continuar em outra seção, clica em "Soccer" e confere
        de novo. Dá erro se mesmo assim a grade for de outra seção."""
        mudou = False
        for tentativa in (1, 2):
            try:
                p.wait_for_selector(".SportMenuItemComponent.sp29 .market[data-id]", state="attached",
                                    timeout=15000 if tentativa == 1 else 5000)
            except PWTimeout:
                pass
            for _ in range(4):
                clicou = p.evaluate(MENU_JS, MERCADO_MATCHES)
                if not clicou:
                    break
                print(f"Menu do PS3838 ajustado: {clicou}.")
                mudou = True
                p.wait_for_timeout(espera_ms)  # a grade recarrega depois do clique
            ativo, titulo = p.evaluate(ATIVO_JS), p.evaluate(TITULO_JS)
            if ativo == MERCADO_MATCHES and not OUTRA_SECAO.search(titulo) and "EARLY" not in titulo.upper():
                return mudou
            if tentativa == 2 or not p.evaluate(FUTEBOL_JS):
                break
            print(f"Menu do PS3838 fora de Matches (título: {titulo or 'nenhum'}): abrindo Soccer de novo.")
            mudou = True
            p.wait_for_timeout(espera_ms)
        if ativo not in (None, MERCADO_MATCHES):
            raise RuntimeError(f"não consegui selecionar Matches no menu (ativo: {ativo}) {p.evaluate(DIAG_JS)}")
        if OUTRA_SECAO.search(titulo):
            raise RuntimeError(f"a grade continua em {titulo.strip()}: {p.evaluate(DIAG_JS)}")
        if ativo is None:
            print("AVISO: não achei o menu de futebol (Matches / Team Totals) na página:", p.evaluate(DIAG_JS))
        return mudou

    def is_logged_out(self) -> bool:
        try:
            return not self._logado()
        except Exception:
            return False  # página navegando no meio da checagem

    # ---------- grade ----------
    def feed_age_s(self) -> float:
        """Segundos desde a última mudança na grade; 0 se não há jogo ao vivo (nada a atualizar)."""
        return self.page.evaluate(
            """() => !document.querySelector('.odds-container-live table.events [data-home-team]') ? 0
                 : window.__psBot ? (Date.now() - window.__psBot.lastMut) / 1000 : 1e9""")

    def live_lines(self) -> List[Line]:
        if not self._logado():  # visitante vê odds atrasadas
            raise RuntimeError("PS3838 sem login: não uso as odds de visitante (atrasadas)")
        return linhas_da_grade(self.page.evaluate(GRADE_JS))

    def odds_intervalo(self) -> List[dict]:
        """Odds de gols e handicap dos jogos que estão no intervalo agora (só leitura da tela)."""
        if not self._logado():
            raise RuntimeError("PS3838 sem login: não uso as odds de visitante (atrasadas)")
        return odds_do_intervalo(self.page.evaluate(INTERVALO_JS))

    def odds_secao(self, jogos_por_secao: dict) -> dict:
        """{seção: jogos de odds_intervalo} -> {seção: odds}. Usa uma segunda aba da mesma sessão, fechada no fim:
        a aba das apostas nunca sai de Matches. Uma seção que falha não aparece no resultado."""
        out: dict = {}
        mexeu = False
        p = self.ctx.new_page()
        try:
            p.goto(self.cfg.ps_url, wait_until="domcontentloaded", timeout=20000)
            p.wait_for_selector(LOGADO, state="attached", timeout=10000)  # visitante vê odds atrasadas
            p.wait_for_selector(".SportMenuItemComponent.sp29 .market[data-id]", state="attached", timeout=10000)
            for secao, jogos in jogos_por_secao.items():
                menu, pronta = SECOES[secao]
                if not p.locator(f'.SportMenuItemComponent.sp29 .market[data-id="{menu}"]').count():
                    out[secao] = []  # hoje o site não oferece essa seção
                    continue
                mexeu = True
                try:
                    for _ in range(4):
                        if not p.evaluate(MENU_JS, menu):
                            break
                        p.wait_for_timeout(300)
                    p.wait_for_function(pronta, timeout=8000)
                    p.wait_for_timeout(500)
                    out[secao] = juntar_ao_jogo(odds_do_intervalo(p.evaluate(INTERVALO_JS), secao), jogos, secao)
                except PWTimeout:
                    print(f"   {secao}: a seção não mostrou jogos ao vivo")
        finally:
            try:
                if mexeu:  # o site lembra a última seção: volta para Matches mesmo se a leitura falhou
                    self._ir_para_matches(p, espera_ms=400)
            except Exception as e:
                print("   AVISO: a segunda aba não voltou para Matches:", (str(e).splitlines() or [""])[0][:200])
            finally:
                p.close()
        return out

    def line_on_screen(self, lid: str) -> bool:
        return bool(self.page.evaluate("(id) => !!document.getElementById(id)", lid))

    def read_credit(self) -> float:
        """Saldo disponível no topo da página; 0 se não conseguir ler (o bot então não aposta).
        Há dois desenhos: conta comum (.balance .total) e conta com bônus (.dropdown-wrapper.balance)."""
        p = self.page
        bonus = p.locator(".dropdown-wrapper.balance").count() > 0
        try:  # saldo oculto ("....."): usa o próprio botão de olho do site
            if bonus and p.locator(".dropdown-wrapper.balance .balance-hidden").count():
                p.locator(".dropdown-wrapper.balance .balance-detail").first.click(timeout=5000)
                p.locator(".balance-total .icon-eye-blind-dark").first.click(timeout=5000)
                p.locator(".dropdown-wrapper.balance .balance-detail").first.click(timeout=5000)
            elif p.locator(".AccountInfoComponent .balance .icon-eye-blind").count():
                p.locator(".AccountInfoComponent .balance .icon-eye-blind").first.click(timeout=5000)
                p.wait_for_selector(".AccountInfoComponent .balance .icon-eye", timeout=5000)
        except Exception:
            return 0.0
        vis = p.locator(".dropdown-wrapper.balance .balance-visible" if bonus else ".AccountInfoComponent .balance .total")
        if not vis.count() or vis.locator(".hiddenNumber").count():
            return 0.0
        return numero(vis.first.inner_text()) or 0.0

    # ---------- cupom ----------
    def _cupom(self) -> List[dict]:
        return self.page.evaluate(CUPOM_JS)

    def close_slip(self) -> None:
        """Tira todas as seleções do cupom (não afeta apostas já aceitas)."""
        for _ in range(10):
            if not self.page.evaluate(
                """() => { const b = document.querySelector('.SingleBetComponent .BetItemComponent .remove-icon');
                     if (b) b.click(); return !!b; }"""):
                break
            self.page.wait_for_timeout(200)

    def open_under_slip(self, lid: str) -> Optional[dict]:
        """Clica no Under da linha e lê o cupom."""
        p = self.page
        self.close_slip()
        if self._cupom():
            raise RuntimeError("não consegui esvaziar o cupom")
        if not p.evaluate("(id) => { const a = document.getElementById(id); if (a) a.click(); return !!a; }", lid):
            return None
        fim, it = time.time() + 12, None
        while time.time() < fim:
            its = self._cupom()
            it = its[0] if len(its) == 1 else None
            if it and ((numero(it["max"]) or 0) > 0 or (it["erro"] and not it["odd"])):
                break
            p.wait_for_timeout(250)
        if not it:
            raise RuntimeError("o cupom não abriu com exatamente uma seleção")
        if not mesma_selecao(lid, it["id"]):
            raise RuntimeError(f"seleção do cupom ({it['id']}) diferente da linha pedida ({lid})")
        if p.locator(".SingleBetComponent .truncated-currencies").count():
            raise RuntimeError("cupom em unidade de moeda reduzida (x1000): não suportado")
        odd, mx = parse_odd(it["odd"]), numero(it["max"])
        if odd and odd > 20:
            raise RuntimeError(f"odd {odd} não parece decimal: ajuste o formato para Decimal no site")
        if not mx or not odd:
            print(f"      cupom sem preço/limite: {it['erro'] or 'sem mensagem'}")
            odd = None
        limites = [v for v in (mx, numero(it["max_jogo"])) if v]
        book = {"code": self.cfg.bookie, "checked": True, "price": odd, "min": numero(it["min"]),
                "max": min(limites) if limites else None, "line": lid.split("|")[5]}
        return {"caption": it["texto"], "score": it["placar"], "teams": it["jogo"], "average": odd, "books": [book]}

    def place_open_slip(self, amount: float, min_odd: float, bookie: str = "") -> dict:
        """Preenche e envia o cupom aberto. Só funciona com cfg.simulacao == False."""
        assert not self.cfg.simulacao, "simulação ativa: aposta real bloqueada"
        p = self.page
        its = self._cupom()
        if len(its) != 1 or its[0]["aceita"] or its[0]["pendente"]:
            return {"error": "cupom não está com exatamente uma seleção nova", "messages": []}
        sel_id = its[0]["id"]
        if p.locator(ALERTA).count():
            print("      aviso aberto no site:", " ".join(p.locator(ALERTA).first.inner_text().split())[:300])
            return {"error": "há um aviso aberto no site: feche-o antes de apostar", "messages": []}
        campo = p.locator(".SingleBetComponent .BetItemComponent").locator("input.stake[name=risk], input.stake[name=stake]")
        if campo.count() != 1:
            return {"error": "campo de valor não encontrado no cupom", "messages": []}
        campo.fill(f"{amount:.2f}")
        p.wait_for_timeout(300)
        if numero(campo.input_value()) != round(amount, 2):
            return {"error": f"o cupom mostra valor {campo.input_value()} em vez de {amount:.2f}", "messages": []}

        # escuta a resposta do envio antes de clicar
        respostas = []
        ouvir = lambda r: respostas.append(r) if "bet-placement/" in r.url else None  # noqa: E731
        p.on("response", ouvir)
        try:
            # confere seleção e odd e clica no mesmo instante, para a odd não mudar entre a checagem e o clique
            r = p.evaluate(
                """([id, min]) => {
                    const its = document.querySelectorAll('.SingleBetComponent .BetItemComponent');
                    if (its.length !== 1 || its[0].dataset.id !== id) return 'seleção do cupom mudou';
                    const odd = parseFloat((its[0].querySelector('.odds-info .odds') || {}).innerText);
                    if (!(odd + 1e-9 >= min)) return `odd mudou antes do envio: ${odd} < ${min} (odds changed)`;
                    const b = document.querySelector('.SingleBetComponent .place-bet-btn');
                    if (!b || b.disabled) return 'botão de apostar indisponível';
                    b.click(); return ''; }""",
                [sel_id, min_odd])
            if r:
                return {"error": r, "messages": []}
            return self._resultado(respostas)
        finally:
            p.remove_listener("response", ouvir)

    def _resultado(self, respostas: list, espera_s: float = 45, espera_pendente_s: float = 60) -> dict:
        """Depois do clique. Se o resultado for incerto, o erro NÃO contém "odds"/"price"/"changed": o main só
        repete o envio com essas palavras, e repetir uma aposta incerta poderia duplicá-la."""
        p = self.page
        confirmado = False
        fim = time.time() + espera_s
        while time.time() < fim and not respostas:
            dlg = p.locator(ALERTA)
            if dlg.count() and not confirmado:
                txt = dlg.first.inner_text().strip()
                if re.search(r"confirm bet", txt, re.I):
                    dlg.first.locator(".okBtn").click()
                    confirmado = True
                else:
                    print("      aviso do site:", " ".join(txt.split())[:300])  # fora do erro: poderia conter "odds"
                    return {"error": "o site mostrou um aviso em vez de enviar (veja o log)", "messages": []}
            p.wait_for_timeout(200)
        incerto = "envio sem confirmação: confira em Pending Bets antes de qualquer nova aposta neste jogo"
        if not respostas:
            return {"error": incerto, "messages": []}
        try:
            corpo = respostas[-1].json()
        except Exception:
            return {"error": f"{incerto} (HTTP {respostas[-1].status})", "messages": []}
        status, det = resultado_envio(corpo)
        if status == "ERRO":
            muda = det.upper() in ("LINE_CHANGED", "ODDS_CHANGED", "ODDS_CHANGE")
            return {"error": f"aposta recusada: {det}" + (" (odds changed)" if muda else ""), "messages": []}
        if status == "ACCEPTED":
            return {"error": "", "messages": [f"aceita #{det}"]}
        if status != "PENDING_ACCEPTANCE":
            print("      resposta não reconhecida:", json.dumps(corpo)[:500])
            return {"error": incerto, "messages": []}
        fim = time.time() + espera_pendente_s
        while time.time() < fim:
            its = self._cupom()
            if its and its[0]["aceita"]:
                return {"error": "", "messages": [f"aceita #{det}"]}
            if its and not its[0]["pendente"] and its[0]["erro"]:
                return {"error": "aposta rejeitada pelo site depois da espera", "messages": []}
            p.wait_for_timeout(500)
        # registrada como apostada para não repetir e para contar no limite do dia
        return {"error": "", "messages": [f"ainda pendente de aceitação #{det}"]}


def criar_site(cfg: Config):
    if cfg.site == "ps3838":
        return PS3838Site(cfg)
    from .site import AsianOddsSite
    return AsianOddsSite(cfg)
