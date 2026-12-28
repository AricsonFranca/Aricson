# Robô de música para o TikTok Studio Web

Adiciona uma faixa da biblioteca comercial aos rascunhos, no volume configurado. Roda localmente, sem IA.
Nunca publica, agenda, vincula produto ou autoriza anúncio.

**Situação:** testado só em uma imitação local. Os seletores `A_CALIBRAR` dependem do comando `mapear`;
até serem preenchidos, `executar` se recusa a rodar.

    pip install playwright
    copy config.exemplo.json config.json   (preencha contas, faixas e pausados)
    python robo_musica.py entrar   --conta "@sua_conta"
    python robo_musica.py mapear   --conta "@sua_conta"
    python robo_musica.py executar --conta "@sua_conta" --rascunho "trecho do texto" [--gravar]
    python robo_musica.py executar --conta "@sua_conta" --todos --gravar --limite 5

Sem `--gravar`, apenas simula. O lote exige um rascunho já validado na conta.
Saída: 0 = concluído, 1 = falha em rascunho, 2 = não pôde começar.

Nunca envie ao Git o `config.json` nem as pastas `perfis` (contém o login) e `mapa`.

Testes: `python testes/test_robo_musica.py`
(`ROBO_TESTE_CHROMIUM` aponta para outro Chromium, se necessário).
