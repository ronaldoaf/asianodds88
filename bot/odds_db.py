"""Grava no MySQL as odds de gols (over/under) e de handicap asiático dos jogos no intervalo.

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
# mercado -> (tabela, coluna da linha, odd do 1º lado, odd do 2º lado)
TABELAS = {
    "gols": ("odds_ht_gl_ps3838", "gl", "oo", "ou"),
    "handicap": ("odds_ht_ah_ps3838", "ah", "oh", "oa"),
}
COMENTARIO = {
    "gols": "PS3838 no intervalo: gl = linha de gols do jogo todo, oo = odd over, ou = odd under",
    "handicap": "PS3838 no intervalo: ah = handicap do mandante a partir do placar atual, oh = odd mandante, oa = odd visitante",
}
DADOS_JOGO = ("liga", "home", "away", "gh", "ga", "vh", "va")


def sql_tabela_jogos() -> str:
    return f"""CREATE TABLE IF NOT EXISTS `{JOGOS}` (
  id BIGINT UNSIGNED NOT NULL PRIMARY KEY COMMENT 'id do evento no PS3838',
  visto_utc DATETIME NOT NULL COMMENT 'primeira leitura no intervalo',
  liga VARCHAR(150) NOT NULL, home VARCHAR(120) NOT NULL, away VARCHAR(120) NOT NULL,
  gh TINYINT UNSIGNED NOT NULL, ga TINYINT UNSIGNED NOT NULL,
  vh TINYINT UNSIGNED NOT NULL, va TINYINT UNSIGNED NOT NULL,
  KEY ix_visto (visto_utc)
) DEFAULT CHARSET=utf8mb4 COMMENT='Jogos do PS3838 lidos no intervalo: gh/ga = placar e vh/va = vermelhos no intervalo'"""


def sql_tabela(mercado: str, tab: str = "") -> str:
    padrao, linha, o1, o2 = TABELAS[mercado]
    return f"""CREATE TABLE IF NOT EXISTS `{tab or padrao}` (
  jogo_id BIGINT UNSIGNED NOT NULL COMMENT 'id em {JOGOS}',
  capturado_utc DATETIME NOT NULL,
  `{linha}` DECIMAL(5,2) NOT NULL,
  principal TINYINT(1) NOT NULL,
  `{o1}` DECIMAL(8,3) NOT NULL, `{o2}` DECIMAL(8,3) NOT NULL,
  PRIMARY KEY (jogo_id, capturado_utc, `{linha}`)
) DEFAULT CHARSET=utf8mb4 COMMENT='{COMENTARIO[mercado]}'"""


def sql_insert_jogos() -> str:
    # o placar e os vermelhos ficam com o último valor visto no intervalo (o site às vezes corrige)
    return (f"INSERT INTO `{JOGOS}` (id, visto_utc, {', '.join(DADOS_JOGO)}) VALUES ({', '.join(['%s'] * 9)}) "
            "ON DUPLICATE KEY UPDATE gh=VALUES(gh), ga=VALUES(ga), vh=VALUES(vh), va=VALUES(va)")


def sql_insert(mercado: str) -> str:
    tab, linha, o1, o2 = TABELAS[mercado]
    # IGNORE + chave primária: reenviar um lote não duplica linhas
    return (f"INSERT IGNORE INTO `{tab}` (jogo_id, capturado_utc, `{linha}`, principal, `{o1}`, `{o2}`) "
            "VALUES (%s, %s, %s, %s, %s, %s)")


def converter_formato_antigo(cur) -> None:
    """As primeiras tabelas repetiam os dados do jogo em cada linha. Copia tudo para o formato novo, confere a
    contagem e só então troca os nomes; a tabela original fica guardada com o final _antiga."""
    for mercado, (tab, linha, o1, o2) in TABELAS.items():
        cur.execute("SELECT COUNT(*) FROM information_schema.columns WHERE table_schema = DATABASE() "
                    "AND table_name = %s AND column_name = 'home'", (tab,))
        if not cur.fetchone()[0]:
            continue
        nova = f"{tab}_nova"
        cur.execute(f"DROP TABLE IF EXISTS `{nova}`")  # sobra de uma conversão interrompida
        cur.execute(sql_tabela(mercado, nova))
        cur.execute(f"INSERT IGNORE INTO `{JOGOS}` (id, visto_utc, {', '.join(DADOS_JOGO)}) "
                    f"SELECT evento_id, capturado_utc, {', '.join(DADOS_JOGO)} FROM `{tab}` ORDER BY capturado_utc")
        cur.execute(f"INSERT INTO `{nova}` (jogo_id, capturado_utc, `{linha}`, principal, `{o1}`, `{o2}`) "
                    f"SELECT evento_id, capturado_utc, `{linha}`, principal, `{o1}`, `{o2}` FROM `{tab}`")
        cur.execute(f"SELECT (SELECT COUNT(*) FROM `{tab}`), (SELECT COUNT(*) FROM `{nova}` n JOIN `{JOGOS}` j ON j.id = n.jogo_id)")
        antes, depois = cur.fetchone()
        if antes != depois:
            raise RuntimeError(f"conversão de {tab}: {antes} linhas viraram {depois}; nada foi trocado")
        cur.connection.commit()
        cur.execute(f"RENAME TABLE `{tab}` TO `{tab}_antiga`, `{nova}` TO `{tab}`")
        print(f"Odds do intervalo: {tab} convertida ({depois} linhas); original guardada em {tab}_antiga")


class GravadorOdds:
    def __init__(self, conectar):
        self._conectar = conectar
        self._lotes: deque = deque(maxlen=MAX_LOTES)
        self._acorda, self._fim = threading.Event(), threading.Event()
        self._con = None
        self._ultima: dict = {}   # (evento, mercado) -> hora da última leitura enfileirada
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
                    converter_formato_antigo(cur)
                    for m in TABELAS:
                        cur.execute(sql_tabela(m))
            except Exception:
                con.close()
                raise
            self._con = con
        n = 0
        with self._con.cursor() as cur:
            jogos = {o["evento_id"]: (o["evento_id"], quando, *(o[c] for c in DADOS_JOGO)) for o in odds}
            cur.executemany(sql_insert_jogos(), list(jogos.values()))
            for m in TABELAS:
                linhas = [(o["evento_id"], quando, o["linha"], o["principal"], o["odd1"], o["odd2"])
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
