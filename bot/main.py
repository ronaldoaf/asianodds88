"""Loop principal (equivalente ao ciclo() do bot365_blogabet), apostando Under no intervalo via PS3838 ou AsianOdds.

Uso:  python -m bot.main                  (simulação, padrão)
      SIMULACAO=false python -m bot.main  (apostas reais)
      python -m bot.main --site ps3838 --simular   (PS3838 em simulação, mesmo com SIMULACAO=false no .env)
      python -m bot.main --site ps3838             (PS3838, seguindo o SIMULACAO do .env)
"""
import argparse
import json
import os
import time
import traceback
from pathlib import Path

from .casamento import Casador
from .config import Config
from .modelo import calc_index, perc_banca
from .models import parse_line
from .odds_db import GravadorOdds
from .ps3838 import criar_site
from .stats import fetch_stats
from .strategy import Candidato, avaliar

DIA = 24 * 3600
MAX_TENTATIVAS_TELA = 3   # falhas só de tela/cupom antes de bloquear o jogo por 24 h


class FalhaTela(RuntimeError):
    """Falha ao ler a tela/cupom (não é decisão da estratégia): o jogo pode ser tentado de novo."""


_tentativas_tela: dict = {}


class Estado:
    def __init__(self, path: str):
        self.path = Path(path)
        d = self._ler()
        self.published = d.get("published", [])
        self.errors = d.get("errors", [])
        self.ultimo_ciclo = d.get("ultimo_ciclo")

    def _ler(self) -> dict:
        """Lê o estado; se o arquivo estiver vazio/corrompido (ex.: bot interrompido no meio de uma
        gravação antiga), guarda uma cópia .corrompido e começa do zero em vez de quebrar."""
        if not self.path.exists():
            return {}
        try:
            d = json.loads(self.path.read_text(encoding="utf-8"))
            if not isinstance(d, dict):
                raise ValueError("conteúdo não é um objeto JSON")
            return d
        except (ValueError, UnicodeDecodeError) as e:
            bak = self.path.with_name(f"{self.path.name}.{time.strftime('%Y%m%d-%H%M%S')}.corrompido")
            try:
                os.replace(self.path, bak)
            except OSError:
                bak = None
            print(f"AVISO: {self.path} vazio ou inválido ({e}); começando com estado vazio."
                  + (f" Cópia em {bak}" if bak else ""))
            return {}

    def save(self):
        agora = time.time()
        self.published = [p for p in self.published if p["timestamp"] > agora - 7 * DIA]
        dados = json.dumps({"published": self.published, "errors": self.errors[-50:],
                            "ultimo_ciclo": self.ultimo_ciclo}, ensure_ascii=False, indent=1)
        # gravação atômica: escreve num .tmp e troca de uma vez, para nunca deixar o arquivo pela metade
        tmp = self.path.with_name(self.path.name + ".tmp")
        with open(tmp, "w", encoding="utf-8") as f:
            f.write(dados)
            f.flush()
            os.fsync(f.fileno())
        for tentativa in range(5):
            try:
                os.replace(tmp, self.path)
                return
            except PermissionError:  # Windows: arquivo aberto por outro programa (antivírus, editor)
                if tentativa == 4:
                    raise
                time.sleep(0.2)

    def ja_publicados(self) -> set:
        return {p["home_v_away"] for p in self.published if p["timestamp"] > time.time() - DIA}

    def apostado_hoje(self) -> float:
        hoje = time.strftime("%Y-%m-%d")
        return sum(p.get("valor", 0) for p in self.published
                   if not p.get("simulado") and not p.get("erro") and time.strftime("%Y-%m-%d", time.localtime(p["timestamp"])) == hoje)

    def erro(self, msg: str):
        print("ERRO:", msg)
        self.errors.append({"data": msg, "timestamp": time.time()})


def odd_casa(site, ln, cfg: Config):
    """Abre o cupom da linha e devolve o registro da casa (cfg.bookie) com preço, ou None."""
    slip = site.open_under_slip(ln.lid)
    site.close_slip()
    if not slip:
        return None
    book = next((b for b in slip["books"] if b["code"] == cfg.bookie and b["checked"] and b["price"]), None)
    if book and book["line"] and parse_line(book["line"]) != ln.ft_line:
        return None
    return book


def escolher_linha_casa(site, c: Candidato, cfg: Config, max_linhas: int = 4):
    """A odd da grade é a melhor entre TODAS as casas da AsianOdds, que pode ser bem maior que a da
    casa em que apostamos. Aqui o índice é recalculado com a odd real da casa em cada linha válida,
    e fica a linha de maior índice. Devolve (Line, odd_casa, idx, detalhes)."""
    melhor, detalhes = None, []
    for _idx_feed, ln in c.opcoes[:max_linhas]:
        try:
            book = odd_casa(site, ln, cfg)
        except Exception as e:
            detalhes.append(f"U{ln.ft_line_raw}: erro {str(e).splitlines()[0][:60]}")
            continue
        if not book:
            detalhes.append(f"U{ln.ft_line_raw}: {cfg.bookie} sem preço")
            continue
        idx = calc_index(c.st, ln.ft_line, book["price"])
        detalhes.append(f"U{ln.ft_line_raw}: grade {ln.ft_under} / {cfg.bookie} {book['price']} idx {idx:.4f}")
        if book["price"] >= cfg.odds_minima and (melhor is None or idx > melhor[2]):
            melhor = (ln, book["price"], idx)
    return melhor, detalhes


def apostar(site, c: Candidato, cfg: Config, banca: float, est: Estado,
            ln=None, odds=None, idx=None) -> dict:
    """Abre o cupom, relê a odd da casa, recalcula índice/valor e (se não for simulação) aposta."""
    ln = ln or c.line
    odds = odds if odds is not None else ln.ft_under
    idx = idx if idx is not None else c.idx
    for tentativa in range(1, 4):
        slip = site.open_under_slip(ln.lid)
        if not slip:
            raise RuntimeError(f"Under {ln.ft_line_raw} não encontrado na grade em {c.key}")
        book = next((b for b in slip["books"] if b["code"] == cfg.bookie and b["checked"] and b["price"]), None)
        if not book:
            site.close_slip()
            raise RuntimeError(f"{cfg.bookie} sem preço no cupom de {c.key}")
        if book["line"] and parse_line(book["line"]) != ln.ft_line:
            site.close_slip()
            raise RuntimeError(f"Linha do cupom {book['line']} != {ln.ft_line_raw} em {c.key}")
        if book["price"] != odds:
            idx = calc_index(c.st, ln.ft_line, book["price"])
            print(f"   odd {odds} -> {book['price']} ({cfg.bookie}), idx {idx:.4f}")
            odds = book["price"]
        if odds < cfg.odds_minima:
            site.close_slip()
            raise RuntimeError(f"Cancelada em {c.key}: odd {odds} < odds_minima {cfg.odds_minima}")
        if not idx > cfg.minimo_indice_para_publicar:
            site.close_slip()
            raise RuntimeError(f"Cancelada em {c.key}: com odd {odds} o idx caiu para {idx:.4f}")
        perc = perc_banca(idx, cfg.percentual_de_kelly, cfg.maximo_da_banca_por_aposta)
        valor = round(max(perc * banca, book["min"] or 0), 2)
        if book["max"] and valor > book["max"]:
            valor = float(book["max"])
        if cfg.exposicao_max_dia and est.apostado_hoje() + valor > cfg.exposicao_max_dia:
            site.close_slip()
            raise RuntimeError(f"Exposição do dia atingida, não apostou em {c.key}")
        res = {"odds": odds, "idx": idx, "perc": perc, "valor": valor, "bookie": cfg.bookie}
        if cfg.simulacao:
            site.close_slip()
            return {**res, "simulado": True}
        r = site.place_open_slip(valor, odds, cfg.bookie)  # odd mínima = a odd lida: não aceita pior
        site.close_slip()
        if not r["error"]:
            return {**res, "mensagens": r["messages"][-5:]}
        if tentativa == 3 or not any(w in r["error"].lower() for w in ("odds", "price", "changed")):
            raise RuntimeError(f"Aposta não aceita em {c.key}: {r['error']}")
        print("   odd mudou no envio, tentando de novo:", r["error"])
    raise RuntimeError(f"Aposta não confirmada em {c.key}")


def ciclo(site, cfg: Config, est: Estado, casador: Casador):
    stats = fetch_stats(cfg.licenca, cfg.usuario, cfg.max_idade_stats_min)
    lines = site.live_lines()
    cands, desc = avaliar(stats, lines, cfg, est.ja_publicados(), casador)
    est.ultimo_ciclo = {
        "timestamp": time.time(), "stats": len(stats), "linhas_ao": len(lines),
        "candidatos": [{"jogo": c.key, "asianodds": f"{c.partida.home} v {c.partida.away}",
                        "goalline": c.line.ft_line, "oddsU": c.line.ft_under, "idx": round(c.idx, 4)} for c in cands],
        "descartes": desc,
    }
    print(time.strftime("%H:%M:%S"), f"stats {len(stats)} | linhas {len(lines)} | candidatos {len(cands)}",
          {k: len(v) for k, v in desc.items() if v})
    for c in est.ultimo_ciclo["candidatos"]:
        print(f"   cand: {c['jogo']} -> {c['asianodds']} | U{c['goalline']} @{c['oddsU']} | idx {c['idx']}")
    for motivo, jogos in desc.items():
        if jogos and motivo != "ja_publicado":
            print(f"   {motivo}: {'; '.join(jogos)}")
    if stats:
        idades = [(time.time() - float(s.get("ts") or 0)) / 60 for s in stats]
        print(f"   idade das stats: {min(idades):.1f} a {max(idades):.1f} min")
        with open("ciclos.jsonl", "a", encoding="utf-8") as f:
            f.write(json.dumps(est.ultimo_ciclo, ensure_ascii=False) + "\n")
    sels = [c for c in cands if c.idx > cfg.minimo_indice_para_publicar]
    banca = cfg.banca or (site.read_credit() if sels else 0.0)
    if sels and banca <= 0:
        est.erro("Não consegui ler o saldo (Credit) do site: nenhuma aposta neste ciclo")
        est.save()
        return
    for c in sels:
        print(f"{'[SIM]' if cfg.simulacao else '[REAL]'} Under {c.line.ft_line_raw} @{c.line.ft_under} "
              f"em {c.key} ({c.partida.home} v {c.partida.away}), idx {c.idx:.4f}")
        base = {"home_v_away": c.key, "asianodds": f"{c.partida.home} v {c.partida.away}",
                "goalline": c.line.ft_line, "timestamp": time.time()}
        try:
            esc, det = escolher_linha_casa(site, c, cfg)
            for d in det:
                print("     ", d)
            if not esc:
                msg = f"Nenhuma linha com odd da {cfg.bookie} >= {cfg.odds_minima} em {c.key}"
                if det and all(": erro " in d for d in det):
                    raise FalhaTela(msg + " (não conseguiu abrir o cupom)")
                raise RuntimeError(msg)
            ln, odd_pin, idx_pin = esc
            if not idx_pin > cfg.minimo_indice_para_publicar:
                raise RuntimeError(f"Com a odd da {cfg.bookie} o melhor idx é {idx_pin:.4f} (U{ln.ft_line_raw} @{odd_pin}) em {c.key}")
            base.update({"goalline": ln.ft_line, "odd_grade": ln.ft_under})
            r = apostar(site, c, cfg, banca, est, ln=ln, odds=odd_pin, idx=idx_pin)
            print(f"   -> {'simulado' if r.get('simulado') else 'enviado'}: {r['valor']} @ {r['odds']}")
            est.published.append({**base, **r})
        except FalhaTela as e:
            n = _tentativas_tela[c.key] = _tentativas_tela.get(c.key, 0) + 1
            est.erro(f"{e} [tentativa {n}/{MAX_TENTATIVAS_TELA}]")
            if n >= MAX_TENTATIVAS_TELA:
                est.published.append({**base, "odds": c.line.ft_under, "idx": c.idx, "valor": 0, "erro": str(e)})
        except Exception as e:
            # marca mesmo assim para não repetir o jogo em loop (como no bot365_blogabet)
            est.published.append({**base, "odds": c.line.ft_under, "idx": c.idx, "valor": 0, "erro": str(e)})
            est.erro(str(e))
        est.save()
    est.save()


def gravar_odds_intervalo(site, gravador) -> None:
    """Lê as odds dos jogos no intervalo e manda para o MySQL. Qualquer falha aqui só gera aviso."""
    if not gravador:
        return
    pedidas: dict = {}
    try:
        no_intervalo = site.odds_intervalo()
        odds = gravador.adicionar(no_intervalo)
        if odds:
            print(f"   odds do intervalo: {len({o['evento_id'] for o in odds})} jogo(s), {len(odds)} linha(s)")
        pedidas = gravador.secoes_pendentes(no_intervalo)
        if not pedidas:
            return
        t0, lidas = time.time(), {}
        try:
            lidas = site.odds_secao(pedidas)
        finally:
            gravador.adicionar_secoes(pedidas, lidas)
        print("   " + ", ".join(f"{s}: {len({o['evento_id'] for o in lidas.get(s, [])})} de {len(j)} jogo(s)"
                                for s, j in pedidas.items()) + f" ({time.time() - t0:.0f} s)")
    except Exception as e:
        print("AVISO: não li as odds do intervalo:", str(e).splitlines()[0] if str(e) else type(e).__name__)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--site", choices=("asianodds", "ps3838"), default="", help="padrão: SITE do .env, ou asianodds")
    ap.add_argument("--simular", action="store_true", help="força simulação: nunca envia aposta")
    a = ap.parse_args()
    cfg = Config.load(a.site)
    if a.simular:
        cfg.simulacao = True
    if not cfg.licenca or not cfg.usuario:
        raise SystemExit("Defina APOSTEME_LICENCA e APOSTEME_USUARIO no .env")
    print(f"Site: {cfg.site} | Modo: {'SIMULAÇÃO' if cfg.simulacao else 'APOSTAS REAIS'} | casa {cfg.bookie} | idx mín {cfg.minimo_indice_para_publicar}")
    est = Estado(cfg.estado_arquivo)
    casador = Casador(minimo=cfg.jaro_minimo)
    site = criar_site(cfg)
    gravador = GravadorOdds.do_ambiente() if cfg.site == "ps3838" else None
    site.start()
    t_reload = time.time()
    try:
        while True:
            t0 = time.time()
            try:
                if site.is_logged_out() or site.feed_age_s() > 120 or time.time() - t_reload > 30 * 60:
                    print("Recarregando a página (sessão/feed)...")
                    site.reload()
                    t_reload = time.time()
                site.only_live()
                try:
                    ciclo(site, cfg, est, casador)
                finally:  # depois das apostas, para não atrasá-las, e mesmo que as stats falhem
                    gravar_odds_intervalo(site, gravador)
            except Exception as e:
                est.erro(f"ciclo: {e}")
                traceback.print_exc()
                est.save()
            time.sleep(max(1.0, cfg.intervalo_seg - (time.time() - t0)))
    except KeyboardInterrupt:
        pass
    finally:
        site.stop()
        if gravador:
            gravador.fechar()


if __name__ == "__main__":
    main()
