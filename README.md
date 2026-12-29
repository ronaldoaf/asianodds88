# Bot AsianOdds88: Under no intervalo

Versão para a AsianOdds88 do `bot365_blogabet`: em vez de publicar a pick no Blogabet, **aposta o Under** pela interface do site
(conta do site, sem Web API). A estrutura do site está em [docs/estrutura-site.md](docs/estrutura-site.md).

## Ciclo (a cada `INTERVALO_SEG`)
1. Baixa as stats dos jogos no intervalo em `aposte.me/bot/stats.php` (descarta as com mais de `MAX_IDADE_STATS_MIN`).
2. Lê as linhas ao vivo da AsianOdds direto do feed da página (`bot/hook.js`): cada partida tem várias linhas de gols
   do jogo inteiro, com a melhor odd de Over e Under.
3. **Casa os nomes Bet365 → AsianOdds** (`bot/casamento.py`):
   - tabela `aliases.json` (`"nome bet365": "nome asianodds"`), que você pode editar e que o bot vai preenchendo sozinho;
   - comparação time a time, com nomes normalizados (sem acento, sem FC/CF/SC/Club..., abreviações como Utd/Atl/Man/St);
   - categoria precisa bater (feminino `(W)`, sub-xx, reservas);
   - média das notas ≥ `JARO_MINIMO`, pior nota ≥ 0.75, e vantagem clara sobre a 2ª opção;
   - placar igual ao das stats;
   - casos em dúvida vão para `pendentes.json` com as 3 melhores sugestões.
4. Regras do spec: sem cartão vermelho, já publicado nas últimas 24 h, linha equilibrada (`|p_over − 0.5| < MAX_DESEQUILIBRIO_ODDS`),
   `oddsU ≥ ODDS_MINIMA`, maior índice do modelo ONNX, `idx > MINIMO_INDICE`. Extra: não entra se a AsianOdds já mostra o jogo
   depois de `MAX_MINUTO_AO`.
5. Abre o cupom, relê a odd da casa (`AO_BOOKIE`, padrão Pinnacle), confere a linha, **recalcula o índice** se a odd mudou e
   cancela se não passar. Valor = `min(idx × KELLY, MAX) × banca` (banca = `BANCA` ou o "Credit" do site), respeitando o mínimo/máximo
   da casa e `EXPOSICAO_MAX_DIA`. A odd mínima aceita no cupom é a própria odd lida (não aceita pior).
6. Em simulação (`SIMULACAO=true`, padrão) só registra. Tudo vai para `estado.json` (`published`, `errors`, `ultimo_ciclo` com candidatos e descartes).
   Falhas também são registradas para não repetir o jogo.

## Uso
```bash
pip install -r requirements.txt
playwright install chromium
cp ../bot365_blogabet/model.onnx bot/model.onnx   # o modelo não vai para este repo (é público)
cp .env.example .env                              # preencha AO_*, APOSTEME_*
python -m bot.main
```

## PS3838
O mesmo bot funciona no ps3838.com (`bot/ps3838.py`), com o mesmo modelo, regras, valores, `estado.json` e `aliases.json`.
```bash
python -m bot.main --site ps3838 --simular   # nunca envia aposta, mesmo com SIMULACAO=false
python -m bot.main --site ps3838             # segue o SIMULACAO do .env
python -m bot.aposta_teste "Time" --site ps3838            # mostra o cupom, sem apostar
python -m bot.aposta_teste "Time" --site ps3838 --apostar  # pede para digitar SIM e aposta o mínimo
python -m pytest tests -q                    # testes com um site falso local
```
- Login: `LOGIN` e `PASSWORD` em `ps3838/.env`. O bot tenta uma vez; se o site recusar ou pedir código, entre na janela.
- Usa o mesmo `perfil-chrome`: feche o bot da AsianOdds antes. `SITE=ps3838` no `.env` torna o PS3838 o padrão.
- Se o envio ficar sem resposta, o bot registra o jogo e não repete a aposta: confira em Pending Bets.

### Odds do intervalo no MySQL
Com `MYSQL_HOST`, `MYSQL_USER` e `MYSQL_PASS` no ambiente ou no `.env` (`MYSQL_DB` é opcional, padrão `u115106482_half`),
o bot no PS3838 grava as odds dos jogos que estão no intervalo, com as linhas que a grade mostrar: uma vez quando o jogo
entra no intervalo e depois a cada 3 minutos (`INTERVALO_S`), o que dá umas 5 leituras por jogo.
As tabelas são criadas na primeira gravação (`bot/odds_db.py`):
- `jogos_ps3838`: um registro por jogo, com `id` (evento no PS3838), `visto_utc` (primeira leitura), liga, times, placar
  (`gh`, `ga`) e vermelhos (`vh`, `va`) no intervalo;
- `odds_ht_gl_ps3838`: `gl` linha de gols do jogo todo, `oo` odd over, `ou` odd under;
- `odds_ht_ah_ps3838`: `ah` handicap do mandante contado a partir do placar atual, `oh` odd mandante, `oa` odd visitante;
- `odds_ht_tt_ps3838`: gols de cada time (Team Totals), com `lado` H (mandante) ou A (visitante), `gl`, `oo` e `ou`;
- `odds_ht_esc_gl_ps3838` e `odds_ht_esc_ah_ps3838`: total e handicap de escanteios (Corners), com as mesmas colunas de gols.

Team Totals e Corners são lidos uma vez por jogo, em uma segunda aba que abre por alguns segundos depois das apostas do
ciclo; a aba das apostas não sai de Matches. Se o jogo ainda não estiver na seção, o bot tenta até 3 vezes. Os escanteios
do 1º tempo ficam em `ch` e `ca` da `jogos_ps3838` (vazios se o jogo não tem Corners).

Nas de odds: `jogo_id`, `capturado_utc` (UTC) e `principal` (1 = linha principal, 0 = alternativa). Falha no banco só gera aviso: não atrasa nem impede apostas.

## Pontos de atenção
- O modelo foi treinado com odds da Bet365; as da Pinnacle tendem a ser maiores e inflar o índice. Rode em simulação e
  revise `MINIMO_INDICE` antes de apostar.
- A odd usada na triagem é a melhor entre todas as casas da AsianOdds; a decisão final usa a odd da `AO_BOOKIE` no cupom.
- A confirmação depois de "Place Bet" ainda não foi testada com uma aposta real.
- Os termos da AsianOdds88 não proíbem bots explicitamente, mas a conta pode ser limitada a qualquer momento.
