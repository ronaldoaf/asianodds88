"""Grava no MySQL as odds dos jogos no intervalo: gols e handicap (a cada 3 min), gols de cada time e escanteios
(uma vez por jogo).

Credenciais em variáveis de ambiente (ou no .env): MYSQL_HOST, MYSQL_USER, MYSQL_PASS e, opcional, MYSQL_DB.
Sem elas a gravação fica desligada e o bot segue normal.

A escrita roda em uma thread própria: banco lento ou fora do ar não atrasa nem impede as apostas. O que não deu
para gravar fica na memória e é reenviado; se o bot for fechado com o banco fora do ar, essas leituras se perdem.
"""
import os
import threading
import time
from collections import deque
from datetime import datetime, timezone
from typing import List, Optional

BANCO = "u115106482_half"
INTERVALO_S = 180        # uma gravação a cada 3 min por jogo e mercado: umas 5 por intervalo
FOLGA_S = 5              # os ciclos variam um pouco; sem folga, 179 s esperaria mais um ciclo inteiro
MAX_LOTES = 500          # leituras guardadas na memória com o banco fora do ar
ESPERA_MIN_S, ESPERA_MAX_S = 60, 600

JOGOS = "jogos_ps3838"
# Team Totals e Corners: uma leitura por jogo. Se o jogo ainda não aparecer lá, tenta de novo até o limite.
SECOES = ("team_totals", "corners")
TENTATIVAS_SECAO = 3
ESPERA_SECAO_S = 120     # tempo mínimo entre duas aberturas da aba das seções

# mercado -> (tabela, coluna da linha, odd do 1º lado, odd do 2º lado)
TABELAS = {
    "gols": ("odds_ht_gl_ps3838", "gl", "oo", "ou"),
    "handicap": ("odds_ht_ah_ps3838", "ah", "oh", "oa"),
    "gols_time": ("odds_ht_tt_ps3838", "gl", "oo", "ou"),
    "escanteios": ("odds_ht_esc_gl_ps3838", "gl", "oo", "ou"),
    "escanteios_handicap": ("odds_ht_esc_ah_ps3838", "ah", "oh", "oa"),
}
COMENTARIO = {
    "gols": "PS3838 no intervalo: gl = linha de gols do jogo todo, oo = odd over, ou = odd under",
    "handicap": "PS3838 no intervalo: ah = handicap do mandante a partir do placar atual, oh = odd mandante, oa = odd visitante",
    "gols_time": "PS3838 no intervalo: gl = linha de gols de um time (lado H = mandante, A = visitante), oo = over, ou = under",
    "escanteios": "PS3838 no intervalo: gl = linha de escanteios do jogo todo, oo = odd over, ou = odd under",
    "escanteios_handicap": "PS3838 no intervalo: ah = handicap de escanteios do mandante, oh = odd mandante, oa = odd visitante",
}
DADOS_JOGO = ("liga", "home", "away", "gh", "ga", "vh", "va")


def sql_tabela_jogos() -> str:
    return f"""CREATE TABLE IF NOT EXISTS `{JOGOS}` (
  id BIGINT UNSIGNED NOT NULL PRIMARY KEY COMMENT 'id do evento no PS3838',
  visto_utc DATETIME NOT NULL COMMENT 'primeira leitura no intervalo',
  liga VARCHAR(150) NOT NULL, home VARCHAR(120) NOT NULL, away VARCHAR(120) NOT NULL,
  gh TINYINT UNSIGNED NOT NULL, ga TINYINT UNSIGNED NOT NULL,
  vh TINYINT UNSIGNED NOT NULL, va TINYINT UNSIGNED NOT NULL,
  ch TINYINT UNSIGNED NULL, ca TINYINT UNSIGNED NULL,
  KEY ix_visto (visto_utc)
) DEFAULT CHARSET=utf8mb4 COMMENT='Jogos do PS3838 lidos no intervalo: gh/ga = placar e vh/va = vermelhos, ch/ca = escanteios (NULL se não lidos)'"""


def sql_tabela(mercado: str) -> str:
    tab, linha, o1, o2 = TABELAS[mercado]
    lado = mercado == "gols_time"
    return f"""CREATE TABLE IF NOT EXISTS `{tab}` (
  jogo_id BIGINT UNSIGNED NOT NULL COMMENT 'id em {JOGOS}',
  capturado_utc DATETIME NOT NULL,{"""
  lado CHAR(1) NOT NULL COMMENT 'H = mandante, A = visitante',""" if lado else ""}
  `{linha}` DECIMAL(5,2) NOT NULL,
  principal TINYINT(1) NOT NULL,
  `{o1}` DECIMAL(8,3) NOT NULL, `{o2}` DECIMAL(8,3) NOT NULL,
  PRIMARY KEY (jogo_id, capturado_utc, {'lado, ' if lado else ''}`{linha}`)
) DEFAULT CHARSET=utf8mb4 COMMENT='{COMENTARIO[mercado]}'"""


def sql_insert_jogos() -> str:
    # o placar e os vermelhos ficam com o último valor visto no intervalo (o site às vezes corrige)
    return (f"INSERT INTO `{JOGOS}` (id, visto_utc, {', '.join(DADOS_JOGO)}, ch, ca) VALUES ({', '.join(['%s'] * 11)}) "
            "ON DUPLICATE KEY UPDATE gh=VALUES(gh), ga=VALUES(ga), vh=VALUES(vh), va=VALUES(va), "
            "ch=COALESCE(VALUES(ch), ch), ca=COALESCE(VALUES(ca), ca)")


def sql_insert(mercado: str) -> str:
    tab, linha, o1, o2 = TABELAS[mercado]
    # IGNORE + chave primária: reenviar um lote não duplica linhas
    lado = mercado == "gols_time"
    return (f"INSERT IGNORE INTO `{tab}` (jogo_id, capturado_utc, `{linha}`, principal, `{o1}`, `{o2}`{', lado' if lado else ''}) "
            f"VALUES (%s, %s, %s, %s, %s, %s{', %s' if lado else ''})")


class GravadorOdds:
    def __init__(self, conectar):
        self._conectar = conectar
        self._lotes: deque = deque(maxlen=MAX_LOTES)
        self._acorda, self._fim = threading.Event(), threading.Event()
        self._con = None
        self._ultima: dict = {}   # (evento, mercado) -> hora da última leitura enfileirada
        self._secoes: dict = {}   # (evento, seção) -> [tentativas, hora]
        self._ultima_secao = 0.0
        self._avisou_ok = False
        self._t = threading.Thread(target=self._loop, name="odds-mysql", daemon=True)
        self._t.start()

    @classmethod
    def do_ambiente(cls) -> Optional["GravadorOdds"]:
        faltam = [n for n in ("MYSQL_HOST", "MYSQL_USER", "MYSQL_PASS") if not os.environ.get(n)]
        if faltam:
            print(f"Odds do intervalo: gravação DESLIGADA, faltam {', '.join(faltam)} no ambiente ou no .env")
            return None
        try:
            import pymysql
        except ImportError:
            print("Odds do intervalo: gravação DESLIGADA, rode: pip install -r requirements.txt")
            return None
        banco = os.environ.get("MYSQL_DB") or BANCO
        print(f"Odds do intervalo: gravando no MySQL, banco {banco}")
        return cls(lambda: pymysql.connect(
            host=os.environ["MYSQL_HOST"], user=os.environ["MYSQL_USER"], password=os.environ["MYSQL_PASS"],
            database=banco, charset="utf8mb4", connect_timeout=10, read_timeout=20, write_timeout=20))

    def adicionar(self, odds: List[dict], quando: Optional[float] = None) -> List[dict]:
        """Enfileira, sem esperar o banco, a parte da leitura (saída de PS3838Site.odds_intervalo) dos jogos e
        mercados que não foram gravados nos últimos INTERVALO_S. Devolve o que enfileirou."""
        agora = time.time() if quando is None else quando
        self._ultima = {k: t for k, t in self._ultima.items() if agora - t < INTERVALO_S - FOLGA_S}
        novas = [o for o in odds if (o["evento_id"], o["mercado"]) not in self._ultima]
        if novas:
            self._ultima.update({(o["evento_id"], o["mercado"]): agora for o in novas})
            t = datetime.fromtimestamp(agora, timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
            self._lotes.append((t, novas))
            self._acorda.set()
        return novas

    def secoes_pendentes(self, odds: List[dict], quando: Optional[float] = None) -> dict:
        """{seção: jogos no intervalo que faltam ler nela}; vazio se não é hora de abrir a aba."""
        agora = time.time() if quando is None else quando
        if agora - self._ultima_secao < ESPERA_SECAO_S:
            return {}
        self._secoes = {k: v for k, v in self._secoes.items() if agora - v[1] < 3 * 3600}
        jogos = {o["evento_id"]: o for o in odds}
        out = {}
        for s in SECOES:
            faltam = [j for ev, j in jogos.items() if self._secoes.get((ev, s), [0])[0] < TENTATIVAS_SECAO]
            if faltam:
                out[s] = faltam
        return out

    def adicionar_secoes(self, pedidas: dict, lidas: dict, quando: Optional[float] = None) -> List[dict]:
        """Enfileira o que foi lido e marca cada jogo pedido: pronto se veio alguma odd, senão mais uma tentativa."""
        agora = self._ultima_secao = time.time() if quando is None else quando
        for s, jogos in pedidas.items():
            vieram = {o["evento_id"] for o in lidas.get(s, [])}
            for j in jogos:
                k = (j["evento_id"], s)
                self._secoes[k] = [TENTATIVAS_SECAO if k[0] in vieram else self._secoes.get(k, [0])[0] + 1, agora]
        return self.adicionar([o for v in lidas.values() for o in v], agora)

    def fechar(self, espera_s: float = 15) -> None:
        self._fim.set()
        self._acorda.set()
        self._t.join(espera_s)

    # ---------- thread ----------
    def _gravar(self, quando: str, odds: List[dict]) -> int:
        if self._con is None:
            con = self._conectar()
            try:
                with con.cursor() as cur:
                    cur.execute(sql_tabela_jogos())
                    for col in ("ch", "ca"):  # a tabela foi criada sem escanteios em 29/12/2026
                        cur.execute(f"ALTER TABLE `{JOGOS}` ADD COLUMN IF NOT EXISTS {col} TINYINT UNSIGNED NULL")
                    for m in TABELAS:
                        cur.execute(sql_tabela(m))
            except Exception:
                con.close()
                raise
            self._con = con
        n = 0
        with self._con.cursor() as cur:
            jogos = {o["evento_id"]: (o["evento_id"], quando, *(o[c] for c in DADOS_JOGO), o.get("ch"), o.get("ca"))
                     for o in odds}
            cur.executemany(sql_insert_jogos(), list(jogos.values()))
            for m in TABELAS:
                linhas = [(o["evento_id"], quando, o["linha"], o["principal"], o["odd1"], o["odd2"],
                           *([o["time"]] if m == "gols_time" else []))
                          for o in odds if o["mercado"] == m]
                if linhas:
                    cur.executemany(sql_insert(m), linhas)
                    n += len(linhas)
        self._con.commit()
        return n

    def _desconectar(self) -> None:
        con, self._con = self._con, None
        try:
            if con:
                con.close()
        except Exception:
            pass

    def _loop(self) -> None:
        espera = ESPERA_MIN_S
        while True:
            self._acorda.wait()
            self._acorda.clear()
            while self._lotes:
                lote = self._lotes[0]
                try:
                    n = self._gravar(*lote)
                except Exception as e:
                    self._desconectar()
                    print(f"AVISO: odds do intervalo não gravadas ({type(e).__name__}: {str(e)[:200]}); "
                          f"{len(self._lotes)} leitura(s) na fila, nova tentativa em {espera} s")
                    if self._fim.wait(espera):
                        return
                    espera = min(espera * 2, ESPERA_MAX_S)
                    continue
                espera = ESPERA_MIN_S
                if self._lotes and self._lotes[0] is lote:  # a fila cheia pode já ter descartado este
                    self._lotes.popleft()
                if not self._avisou_ok:
                    print(f"Odds do intervalo: primeira leitura gravada no MySQL ({n} linhas)")
                    self._avisou_ok = True
            if self._fim.is_set():
                self._desconectar()
                return
