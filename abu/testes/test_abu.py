"""Testes contra uma imitação local do TikTok Studio. Não acessam o TikTok."""
import contextlib
import functools
import http.server
import io
import json
import os
import struct
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

from playwright.sync_api import sync_playwright

AQUI = Path(__file__).resolve().parent
sys.path[:0] = [str(AQUI.parent), str(AQUI)]
import abu  # noqa: E402
import assistente  # noqa: E402
import preparo as p  # noqa: E402
import tela as t  # noqa: E402
from test_preparo import DESCRICAO, FICHA_NOVA, PNG_FIM, mp4  # noqa: E402

LONGA = {"id": "101", "nome": "Tiktok All Star", "tempo": "00:30"}
CURTA = {"id": "102", "nome": "Vinheta", "tempo": "00:12"}
OUTRA = {"id": "103", "nome": "Future", "tempo": "00:33"}
AMANHA = (datetime.now(p.BRASILIA) + timedelta(days=1)).replace(hour=19, minute=30, second=0, microsecond=0)


class Silencioso(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *_):
        pass


def rascunho(texto, ident, **mudancas):
    return {"id": ident, "descricao": texto, "capa": "antiga", "data": f"{AMANHA:%Y-%m-%d}", "hora": "19:30", "original": 0,
            "musica": None, "divulgacao": True, "sua": False, "marca": True, "ia": True, "adulto": False, "vm": True,
            "vc": True, **mudancas}


class Testes(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.srv = http.server.ThreadingHTTPServer(
            ("127.0.0.1", 0), functools.partial(Silencioso, directory=str(AQUI)))
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()
        cls.pw = sync_playwright().start()
        cls.nav = cls.pw.chromium.launch(executable_path=os.environ.get("ROBO_TESTE_CHROMIUM"))

    @classmethod
    def tearDownClass(cls):
        cls.nav.close()
        cls.pw.stop()
        cls.srv.shutdown()
        cls.srv.server_close()

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.raiz = Path(tmp.name)
        pasta = self.raiz / "SLOT_06_19h30_SKU_061_COLA"
        pasta.mkdir()
        (pasta / p.FICHA).write_bytes(FICHA_NOVA.encode())
        (pasta / p.VIDEO).write_bytes(mp4())
        (pasta / p.CAPA).write_bytes(b"\x89PNG\r\n\x1a\n" + struct.pack(">I4sII", 13, b"IHDR", 1080, 1920) + bytes(9) + PNG_FIM)
        base = f"http://127.0.0.1:{self.srv.server_port}/estudio_falso.html"
        self.cfg = json.loads((AQUI.parent / "config.exemplo.json").read_text(encoding="utf-8"))
        self.cfg.update(url_rascunhos=base + "?tela=rascunhos", url_publicacoes=base + "?tela=publicacoes",
                        url_upload=base + "?tela=upload", ritmo_digitacao_ms=0,
                        contas={"@teste": {"navegador": None, "pausados": ["Pausado"]}},
                        tempos_s={"tela": 1.5, "curto": 1, "pausa": 0.02, "upload": 1.5, "processar": 1.5,
                                  "verificar": 3, "favoritos": 0.4, "rolar": 0.3, "reler": 0.5, "titular": 0})
        self.cfg["regras"].update(hashtags_obrigatorias=[], hashtags_vedadas=[], disco_minimo_gib=0, bloqueios=[])
        self.ordem = {
            "ordem_id": "T-1", "tipo": "INCLUSAO", "conta": "@teste", "slot": AMANHA.isoformat(), "sku": "061",
            "produto": "Cola Epóxi 20g", "pasta": str(pasta), "modo": "PILOTO", "gravar": True,
            "elegibilidade": {"g0_liberado": True, "estoque_ok": True, "aprovado_por": "titular",
                              "aprovado_em": "2027-01-02", "fonte": "inventário"}}
        self.pagina = self.nav.new_context(timezone_id="America/Sao_Paulo").new_page()
        self.addCleanup(self.pagina.context.close)
        self.montar()

    def montar(self, **mudancas):
        estado = {"conta": "@teste", "falha": "", "favoritas": [CURTA, LONGA, OUTRA], "publicadas": [
            {"titulo": "Luz Espeto Jardim: destaque plantas e vasos", "data": "28 de dez, 21:30 (GMT-3) Sao Paulo"}],
            "itens": [rascunho("Escorredor de louça dobrável para a pia", "257251100001"),
                      rascunho("Pausado: item que ninguém pode abrir", "257251100002")], **mudancas}
        self.pagina.goto(self.cfg["url_rascunhos"])
        self.pagina.evaluate("e => localStorage.estado = e", json.dumps(estado))

    def estado(self):
        return json.loads(self.pagina.evaluate("localStorage.estado"))

    def revisao(self, correcoes, texto=DESCRICAO, ordem=None, **mudancas):
        """Deixa na conta um rascunho deste item e prepara a ordem de revisão dele."""
        self.montar(**{k: v for k, v in mudancas.items() if k in ("falha", "favoritas")},
                    itens=[rascunho("Escorredor de louça dobrável para a pia", "257251100001"),
                           rascunho("Pausado: item que ninguém pode abrir", "257251100002"),
                           rascunho(texto, "257251100003", **{k: v for k, v in mudancas.items() if k not in ("falha", "favoritas")})])
        self.ordem.update(tipo="REVISAO", draft_id="257251100003", correcoes=correcoes, **(ordem or {}))

    def rodar(self, **mudancas):
        diario = p.Diario(self.raiz)
        plano = p.preparar({**self.ordem, **mudancas}, self.cfg)
        diario.conferir(plano)
        r, saida = abu.Execucao(self.cfg, plano, t.Estudio(self.cfg, plano["conta"], self.pagina, self.raiz),
                                diario, "pacote").executar()
        final = self.estado()
        for proibido in ("publicou", "excluiu", "descartou", "substituiu", "cortou"):
            self.assertNotIn(proibido, final)
        return r, saida

    def falhou(self, codigo, trecho, saida=2, salvou=False, **mudancas):
        r, codigo_saida = self.rodar(**mudancas)
        self.assertEqual(codigo_saida, saida, r)
        self.assertIn(codigo, r["codigos"], r.get("erro"))
        self.assertIn(trecho, r["erro"]["motivo"])
        self.assertEqual("salvamentos" in self.estado(), salvou)
        return r

    # --- inclusão
    def test_inclusao_completa(self):
        r, saida = self.rodar()
        self.assertEqual(saida, 0, r.get("erro"))
        novo = self.estado()["itens"][0]
        self.assertEqual(novo["descricao"].rstrip(), DESCRICAO)
        self.assertEqual((novo["data"], novo["hora"]), (f"{AMANHA:%Y-%m-%d}", "19:30"))
        self.assertTrue(novo["capa"].startswith("CAPA.png"))
        self.assertEqual([novo[n] for n in ("divulgacao", "sua", "marca", "ia", "adulto", "vm", "vc")],
                         [True, False, True, True, False, True, True])
        self.assertEqual(novo["musica"], {"nome": "Tiktok All Star", "id": "101", "db": -40})  # a 1ª é curta demais
        self.assertEqual(novo["original"], 0)
        self.assertEqual(r["codigos"], ["RASCUNHO_SALVO", "MUSICA_VALIDADA"])
        self.assertEqual((r["contagem_antes"], r["contagem_depois"], r["draft_id"]), (2, 3, novo["id"]))
        self.assertEqual({v["resultado"] for v in r["verificacoes"].values()}, {"PASS"})
        self.assertEqual(p.Diario(self.raiz).registros()[0]["fase"], "FECHAMENTO")
        with self.assertRaisesRegex(p.Recusa, "já foi executada"):
            self.rodar()

    def test_outro_mes(self):
        longe = (AMANHA + timedelta(days=33)).replace(hour=8, minute=5)
        r, saida = self.rodar(slot=longe.isoformat())
        self.assertEqual(saida, 0, r.get("erro"))
        novo = self.estado()["itens"][0]
        self.assertEqual((novo["data"], novo["hora"]), (f"{longe:%Y-%m-%d}", "08:05"))

    def test_horario_vencido_salva_sem_data(self):
        r, saida = self.rodar(slot=(datetime.now(p.BRASILIA) + timedelta(minutes=5)).isoformat())
        self.assertEqual(saida, 0, r.get("erro"))
        self.assertIn("HORARIO_VENCIDO", r["codigos"])
        self.assertIsNone(self.estado()["itens"][0]["data"])

    def test_sem_favorita_util_salva_sem_musica(self):
        for favoritas in ([], [CURTA]):
            with self.subTest(favoritas):
                self.montar(favoritas=favoritas)
                r, saida = self.rodar(ordem_id=f"T-{len(favoritas)}")
                self.assertEqual(saida, 0, r.get("erro"))
                self.assertIn("PENDENTE_MUSICA_HUMANA", r["codigos"])
                self.assertIsNone(self.estado()["itens"][0]["musica"])
                for caminho in p.Diario(self.raiz).itens.glob("*.json"):
                    caminho.unlink()

    def test_duplicidade(self):
        self.montar(itens=[rascunho(DESCRICAO, "257251100009"), rascunho("Pausado: item", "257251100002")])
        self.falhou("RECONCILIACAO_NECESSARIA", "já existe um rascunho", saida=1)
        self.montar(publicadas=[{"titulo": DESCRICAO, "data": "1 de jan, 10:00"}])
        self.falhou("RECONCILIACAO_NECESSARIA", "já existe publicação", saida=1)
        meses = "jan fev mar abr mai jun jul ago set out nov dez".split()
        perto = AMANHA + timedelta(hours=30)
        self.montar(publicadas=[{"titulo": "Conheça a cola epóxi 20g", "data":
                                 f"{perto.day} de {meses[perto.month - 1]}, {perto:%H:%M} (GMT-3) Sao Paulo"}])
        self.falhou("ELEGIBILIDADE_DIVERGENTE", "menos de 48 h", saida=1)
        self.assertNotIn("envios", self.estado())
        self.assertEqual(p.Diario(self.raiz).registros(), [])  # nada foi tentado: a ordem pode voltar

    def test_limite_de_50(self):
        self.montar(itens=[rascunho(f"Pausado: item de número {i}", str(257251100100 + i)) for i in range(50)])
        self.falhou("RECONCILIACAO_NECESSARIA", "50 rascunhos")

    def parada(self, falha, trecho):
        self.montar(falha=falha)
        r = self.falhou("NAO_ENVIADO", trecho)
        self.assertTrue(any(Path(e).with_suffix(".json").exists() for e in r["evidencias"]))
        with self.assertRaisesRegex(p.Recusa, "TRAVA_ABERTA"):
            self.rodar(ordem_id="T-2")
        self.assertTrue(p.Diario(self.raiz).liberar("@teste", "INCLUSAO", "conferi"))

    def test_parada_no_envio(self):
        self.parada("envio", "falha no envio")

    def test_parada_por_janela(self):
        self.parada("janela", "Janela inesperada")

    def test_parada_no_processamento(self):
        self.parada("processando_sempre", "não ficou pronta")

    def test_parada_no_texto(self):
        self.parada("texto_errado", "não ficou igual")

    def test_parada_na_capa(self):
        self.parada("capa", "capa não mudou")

    def test_parada_por_musica_longa(self):
        self.parada("musica_longa", "mais longa")

    def test_parada_no_volume(self):
        self.parada("volume", "volume não ficou")

    def test_nao_salvou(self):
        self.montar(falha="nao_salva")
        self.falhou("RECONCILIACAO_NECESSARIA", "contagem 2 -> 2", salvou=True)
        self.assertEqual(p.Diario(self.raiz).registros()[0]["fase"], "PRE_SALVAMENTO")  # só o titular conclui

    def test_salvou_diferente(self):
        self.montar(falha="perde_musica")
        self.assertIn("RASCUNHO_SALVO", self.falhou("ERRO", "não confere", salvou=True)["codigos"])

    def test_agendamento_nao_persistiu(self):
        self.montar(falha="perde_data")
        r, saida = self.rodar()
        self.assertEqual(saida, 0, r.get("erro"))
        self.assertIn("UI_NAO_PERSISTE_AGENDAMENTO", r["codigos"])

    def verificacao(self, falha, codigo):
        self.montar(falha=falha)
        r, saida = self.rodar()
        self.assertEqual(saida, 0, r.get("erro"))
        self.assertEqual(r["codigos"][:-2], [codigo] if codigo else [])

    def test_verificacao_no_limite_diario(self):
        self.verificacao("limite", "LIMITE_10_DIA_ATINGIDO")

    def test_verificacao_com_erro_repetido(self):
        self.verificacao("erro_verificacao", "ERRO_APOS_RETENTATIVA")

    def test_verificacao_com_erro_uma_vez(self):
        self.verificacao("erro_uma_vez", None)

    def test_verificacao_com_problema(self):
        self.verificacao("problema", "PROBLEMA_DETECTADO")

    def test_verificacao_sem_fim(self):
        self.verificacao("sem_fim", "NAO_CONCLUIDA_NO_PRAZO")

    def test_verificacao_sem_fim_perto_da_reserva_ainda_salva(self):
        original = t.Estudio.verificar

        def apertado(tela, prazo):  # sobram poucos segundos quando a verificação começa
            execucao = self.execucao
            execucao.fim_previsto -= execucao.sobra() - 22
            return original(tela, max(1, execucao.sobra() - 20))
        criar = abu.Execucao.__init__

        def guardar(execucao, *dados, **nomes):
            criar(execucao, *dados, **nomes)
            self.execucao = execucao
        with mock.patch.object(t.Estudio, "verificar", apertado), mock.patch.object(abu.Execucao, "__init__", guardar):
            self.verificacao("sem_fim", "NAO_CONCLUIDA_NO_PRAZO")

    def test_piloto_vale_so_para_o_que_fez(self):
        self.revisao(["descricao"], texto="Cola velha que o titular mandou trocar",
                     ordem={"trecho_atual": "Cola velha que o titular mandou trocar"})
        self.assertEqual(self.rodar()[1], 0)
        arquivo = self.raiz / "homologacao.json"
        self.assertTrue(abu.provado(arquivo, "@teste", "REVISAO", ["descricao"], "pacote"))
        self.assertFalse(abu.provado(arquivo, "@teste", "REVISAO", ["descricao", "musica"], "pacote"))
        self.assertFalse(abu.provado(arquivo, "@teste", "INCLUSAO", [], "pacote"))

    def test_acha_o_rascunho_por_qualquer_texto_conhecido(self):
        atual = "Cola nova, com o texto que o titular aprovou depois da ficha"
        self.revisao(["musica"], texto=atual, ordem={"trecho_atual": ["Outro texto que chegou a ser aprovado", atual]})
        r, saida = self.rodar()
        self.assertEqual(saida, 0, r.get("erro"))
        self.assertNotIn("DESCRICAO_DIFERENTE", r["codigos"])
        self.assertEqual(self.estado()["itens"][2]["descricao"], atual)

    def test_48h_dispensado_pelo_titular(self):
        meses = "jan fev mar abr mai jun jul ago set out nov dez".split()
        perto = AMANHA + timedelta(hours=30)
        self.montar(publicadas=[{"titulo": "Conheça a cola epóxi 20g", "data":
                                 f"{perto.day} de {meses[perto.month - 1]}, {perto:%H:%M} (GMT-3) Sao Paulo"}])
        r, saida = self.rodar(dispensa_48h="titular")
        self.assertEqual(saida, 0, r.get("erro"))
        self.assertTrue(any("dispensado" in a for a in r["avisos"]))

    def test_navegador_do_titular(self):
        """Liga em um navegador já aberto, trabalha em aba própria e deixa o navegador e as outras abas como estavam."""
        perfil = self.raiz / "User Data"
        (perfil / "Default").mkdir(parents=True)
        programa = os.environ.get("ROBO_TESTE_CHROMIUM") or self.pw.chromium.executable_path

        def abrir():
            (perfil / "DevToolsActivePort").unlink(missing_ok=True)
            processo = subprocess.Popen([programa, "--headless=new", "--no-sandbox", "--no-first-run", "--remote-debugging-port=0",
                                         f"--user-data-dir={perfil}", "about:blank"], env={**os.environ, "TZ": "America/Sao_Paulo"},
                                        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            for _ in range(80):
                if (perfil / "DevToolsActivePort").exists():
                    break
                time.sleep(0.1)
            self.addCleanup(processo.wait)
            self.addCleanup(processo.terminate)
            return processo

        def programa_abu(*args, entrada=""):
            return subprocess.run([sys.executable, str(AQUI.parent / "abu.py"), *args, "--config", str(self.raiz / "c.json")],
                                  input=entrada, capture_output=True, text=True, timeout=60)
        self.cfg["contas"]["@teste"].update(navegador="chrome", meu_navegador=True, pasta_do_navegador=str(perfil))
        (self.raiz / "c.json").write_text(json.dumps({**self.cfg, "pasta_dados": str(self.raiz / "dados")}), encoding="utf-8")
        r = programa_abu("entrar", "--conta", "@teste", entrada="\np\n")  # navegador fechado: explica o que fazer
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        self.assertIn("est\\xe1 desmarcada", r.stdout)
        self.assertIn("chrome://inspect/#remote-debugging", r.stdout)

        (perfil / "DevToolsActivePort").write_text("1\n/devtools/browser/velho")  # sobrou de uma sessão anterior
        self.assertIn("est\\xe1 atendendo", programa_abu("entrar", "--conta", "@teste", entrada="p\n").stdout)

        processo = abrir()
        porta = (perfil / "DevToolsActivePort").read_text().split()[0]
        meu = self.pw.chromium.connect_over_cdp(f"http://127.0.0.1:{porta}")
        self.addCleanup(meu.close)
        self.pagina = meu.contexts[0].new_page()
        self.revisao(["musica"])
        r = programa_abu("entrar", "--conta", "@teste", entrada="\n")
        self.assertIn("Conta confirmada: @teste. Rascunhos lidos: 3", r.stdout, r.stderr)
        (self.raiz / "o.json").write_text(json.dumps(self.ordem), encoding="utf-8")
        r = programa_abu("executar", "--arquivo", str(self.raiz / "o.json"))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(self.estado()["itens"][2]["musica"]["db"], -40)
        self.assertIsNone(processo.poll())
        self.assertEqual(len(meu.contexts[0].pages), 2)  # as duas de antes; a do robô foi fechada
        meu.close()
        processo.terminate()
        processo.wait()
        preferencias = json.loads((perfil / "Default" / "Preferences").read_text(encoding="utf-8"))
        preferencias.setdefault("partition", {})["default_zoom_level"] = {"x": 2.0}
        (perfil / "Default" / "Preferences").write_text(json.dumps(preferencias), encoding="utf-8")
        abrir()
        porta = (perfil / "DevToolsActivePort").read_text().split()[0]
        meu = self.pw.chromium.connect_over_cdp(f"http://127.0.0.1:{porta}")
        self.addCleanup(meu.close)
        self.pagina = meu.contexts[0].new_page()
        self.revisao(["musica"], ordem={"ordem_id": "T-ZOOM"})  # com zoom na página, nada muda
        self.assertGreater(meu.contexts[0].new_cdp_session(self.pagina).send("Page.getLayoutMetrics")["cssVisualViewport"]["zoom"], 1.3)
        (self.raiz / "o.json").write_text(json.dumps(self.ordem), encoding="utf-8")
        r = programa_abu("executar", "--arquivo", str(self.raiz / "o.json"))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(self.estado()["itens"][2]["musica"]["db"], -40)

    def test_escolhe_a_janela_do_abu(self):
        dados = {"navegador": "msedge", "meu_navegador": True, "pasta_do_navegador": str(self.raiz)}
        with contextlib.redirect_stdout(io.StringIO()):
            abu.pedir_navegador(dados, "@teste", lambda _: "j")
        self.addCleanup(abu.JANELA_DO_ABU.clear)
        contexto = mock.Mock(pages=[self.pagina])
        with mock.patch.object(abu, "abrir_navegador", lambda *_: contexto), \
                mock.patch("playwright.sync_api.sync_playwright", mock.MagicMock()), \
                abu.aba_do_robo({"contas": {"@teste": dados}}, "@teste", self.raiz) as pagina:
            self.assertIs(pagina, self.pagina)

    def test_permissao_nao_aceita(self):
        """O navegador atende, mas recusa a ligação (ninguém clicou em Permitir)."""
        class Recusa(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_error(403)

            def log_message(self, *_):
                pass
        with http.server.ThreadingHTTPServer(("127.0.0.1", 0), Recusa) as srv:
            threading.Thread(target=srv.serve_forever, daemon=True).start()
            (self.raiz / "DevToolsActivePort").write_text(f"{srv.server_port}\n/devtools/browser/x")
            self.cfg["contas"]["@teste"].update(navegador="msedge", meu_navegador=True, pasta_do_navegador=str(self.raiz))
            (self.raiz / "c.json").write_text(json.dumps({**self.cfg, "pasta_dados": str(self.raiz / "dados")}), encoding="utf-8")
            r = subprocess.run([sys.executable, str(AQUI.parent / "abu.py"), "entrar", "--conta", "@teste", "--config",
                                str(self.raiz / "c.json")], input="p\n", capture_output=True, text=True, timeout=60)
            srv.shutdown()
        self.assertIn("Edge recusou a liga", r.stdout, r.stderr)

    # --- assistente
    def assistente(self, respostas, lista):
        """Roda o assistente inteiro, com o teclado simulado e o navegador do teste."""
        base = self.raiz / "programa"
        base.mkdir(exist_ok=True)
        cfg = {**self.cfg, "pasta_dados": str(self.raiz / "dados")}
        (base / "config.json").write_text(json.dumps(cfg), encoding="utf-8")
        (base / "lista.json").write_text(json.dumps(lista), encoding="utf-8")
        respostas, texto, tela = iter(respostas), [], io.StringIO()
        tela.isatty = lambda: True

        def responder(pedido):
            texto.append(pedido)
            return next(respostas)
        contexto = mock.Mock(pages=[self.pagina])
        original = abu.main
        with mock.patch.object(abu, "PASTA", base), mock.patch("builtins.input", responder), \
                mock.patch.object(abu, "abrir_navegador", lambda *_: contexto), \
                mock.patch("playwright.sync_api.sync_playwright", mock.MagicMock()), \
                mock.patch.object(abu, "main", lambda a: original([*a, "--config", str(base / "config.json")])), \
                mock.patch.object(abu, "pacote_sha256", lambda **_: "pacote"), \
                mock.patch.object(assistente.time, "sleep"), \
                contextlib.redirect_stdout(tela), \
                mock.patch.object(assistente, "mostrar_na_tela", lambda: True):
            saida = assistente.main()
        self.assertIsNone(next(respostas, None), "sobrou resposta")
        return saida, tela.getvalue() + "\n".join(texto)

    def item(self, ident, **mudancas):
        ordem = {**self.ordem, "ordem_id": ident}
        del ordem["elegibilidade"]
        return {"nome": "Cola", "ordem": ordem, **mudancas}

    def test_entrar_so_chama_o_titular_se_pedir_login(self):
        pedidos, saida, certa = [], io.StringIO(), self.cfg["url_rascunhos"]
        with contextlib.redirect_stdout(saida):
            abu.entrar(self.pagina, self.cfg, "@teste", self.raiz, None, None)
            self.cfg["url_rascunhos"] = certa.replace("/estudio_falso", "/login/estudio_falso")

            def logar(texto):
                pedidos.append(texto)
                self.cfg["url_rascunhos"] = certa
                self.pagina.goto(certa)
            abu.entrar(self.pagina, self.cfg, "@teste", self.raiz, None, logar)
            self.assertEqual(len(pedidos), 2)
            self.montar(conta="@outra")  # conta errada: a janela continua aberta para trocar

            def trocar(texto):
                pedidos.append(texto)
                self.montar()
                return ""
            abu.entrar(self.pagina, self.cfg, "@teste", self.raiz, trocar, None)
            self.assertIn("Conta errada", pedidos[-1])
            self.montar(conta="@outra")
            with self.assertRaisesRegex(t.Parar, "Conta errada"):
                abu.entrar(self.pagina, self.cfg, "@teste", self.raiz, lambda _: "p", None)
        self.assertEqual(saida.getvalue().count("Conta confirmada: @teste"), 3)

    def test_assistente_espera_fechar_a_outra_janela(self):
        outra = abu.Trava(self.raiz / "dados" / "robo.lock").__enter__()

        def fechar():
            outra.__exit__()
            return ""
        with mock.patch.object(assistente, "conduzir", lambda *_: 0), mock.patch.object(assistente, "mostrar_na_tela", lambda: True), \
                mock.patch.object(abu, "PASTA", self.raiz), mock.patch("builtins.input", lambda _: fechar()):
            (self.raiz / "config.json").write_text(json.dumps({**self.cfg, "pasta_dados": str(self.raiz / "dados")}), encoding="utf-8")
            self.assertEqual(assistente.main(), 0)
        self.assertTrue(outra.arquivo.closed)

    def test_assistente_so_os_100_por_cento_aprovados(self):
        com_duvida = self.item("L-2", perguntas=[{"texto": "Confirma?"}])
        saida, texto = self.assistente(["1", "2", "S", "S"], [com_duvida, self.item("L-1")])
        self.assertEqual(saida, 0, texto)
        self.assertIn("os 1 vídeos 100% aprovados", texto)
        self.assertIn("antes eu pergunto o que falta em 1 deles", texto)
        self.assertEqual(self.estado()["salvamentos"], 1)

    def test_assistente_inclui_todos(self):
        outra = self.raiz / "SLOT_07_20h30_SKU_062_FITA"
        outra.mkdir()
        for nome in (p.VIDEO, p.CAPA):
            (outra / nome).write_bytes((Path(self.ordem["pasta"]) / nome).read_bytes())
        (outra / p.VIDEO).write_bytes(mp4() + b"\0\0\0\x08free")
        (outra / p.FICHA).write_bytes(
            FICHA_NOVA.replace("061", "062").replace("Cola Epóxi 20g", "Fita Forte").replace("Cola que", "Fita que").encode())
        aprovado = {"texto": "Fita Forte para pequenos reparos", "hashtags": "#a1 #b2 #c3 #d4 #e5".split()}
        segundo = self.item("L-2", texto_proposto=aprovado, motivo_do_texto="motivo",
                            perguntas=[{"texto": "Mantém?", "campo": "dispensa_48h"}])
        segundo["ordem"].update(sku="062", produto="Fita Forte", pasta=str(outra), slot=(AMANHA + timedelta(hours=1)).isoformat())
        recusado = self.item("L-3", perguntas=[{"texto": "Liberado?"}])
        lista = [segundo, self.item("L-1"), recusado, self.item("L-4", parado="falta decidir")]
        saida, texto = self.assistente(["1", "3", "N", "S", "S", "S", "S"], lista)
        self.assertEqual(saida, 0, texto)
        self.assertEqual([i["descricao"].split("\n")[0].split(" #")[0] for i in self.estado()["itens"][:2]],
                         [aprovado["texto"], DESCRICAO.split("\n")[0].split(" #")[0]])
        self.assertIn("Falta você conferir", texto)
        tabela = next((self.raiz / "dados" / "relatorios").glob("TABELA_*.csv")).read_text(encoding="utf-8-sig").splitlines()
        self.assertEqual(len(tabela), 3)
        self.assertIn("RASCUNHO_SALVO + MUSICA_VALIDADA", tabela[1])
        self.assertIn("4/50", tabela[2])
        modos = {r["ordem_id"][:3]: json.loads((self.raiz / "dados" / "ordens" / f"{r['ordem_id']}.json").read_text(
            encoding="utf-8"))["modo"] for r in p.Diario(self.raiz / "dados").registros()}
        self.assertEqual(modos, {"L-1": "PILOTO", "L-2": "LOTE"})
        saida, texto = self.assistente(["1"], [segundo, self.item("L-1")])  # o que já foi feito não volta
        self.assertIn("Não há itens para o robô", texto)

    def test_assistente_ensaio_e_trava(self):
        self.revisao(["musica"])
        item = self.item("R-1")
        saida, texto = self.assistente(["1", "E", "1", "S", "S"], [item])
        self.assertEqual(saida, 0, texto)
        self.assertNotIn("salvamentos", self.estado())
        self.assertIn("Ensaio terminado, nada foi salvo", texto)
        self.revisao(["musica"], falha="capa")
        saida, texto = self.assistente(["1", "E", "1", "S", "S"], [item])
        self.assertEqual(saida, 2, texto)
        self.assertIn("Nenhum outro item será feito", texto)
        self.assertEqual(self.assistente(["1", "N"], [item])[0], 1)
        self.revisao(["musica"])
        saida, texto = self.assistente(["1", "S", "1", "1", "S", "S"], [item])
        self.assertEqual(saida, 0, texto)
        self.assertEqual(self.estado()["itens"][2]["musica"]["db"], -40)

    def test_assistente_repete_a_verificacao_que_faltou(self):
        self.montar(falha="sem_cota")
        self.assertEqual(self.assistente(["1", "1", "1", "S", "S"], [self.item("L-1")])[0], 0)
        self.pagina.evaluate("""() => { const e = JSON.parse(localStorage.estado); e.falha = '';
            localStorage.estado = JSON.stringify(e); }""")
        saida, texto = self.assistente(["1", "3", "S", "S"], [self.item("L-1")])
        self.assertEqual(saida, 0, texto)
        self.assertIn("completar: verificacoes", texto)
        self.assertEqual(len(self.estado()["itens"]), 3)
        self.assertIn("Não há itens para o robô", self.assistente(["1"], [self.item("L-1")])[1])

    def mudar(self, **campos):
        self.pagina.evaluate("""c => { const e = JSON.parse(localStorage.estado);
            localStorage.estado = JSON.stringify({...e, ...c}); }""", campos)

    def test_assistente_completa_a_musica_que_faltou(self):
        self.montar(favoritas=[])
        saida, texto = self.assistente(["1", "1", "1", "S", "S"], [self.item("L-1")])
        self.assertEqual(saida, 0, texto)
        self.mudar(favoritas=[LONGA])
        saida, texto = self.assistente(["1", "3", "S", "S"], [self.item("L-1")])
        self.assertEqual(saida, 0, texto)
        itens = self.estado()["itens"]
        self.assertEqual((len(itens), itens[0]["musica"]["db"]), (3, -40))
        self.assertIn("Não há itens para o robô", self.assistente(["1"], [self.item("L-1")])[1])

    def test_assistente_revisao_volta_se_faltou_musica(self):
        self.revisao(["musica", "volume"], favoritas=[])
        item = self.item("R-1")
        self.assertEqual(self.assistente(["1", "1", "1", "S", "S"], [item])[0], 0)
        self.mudar(favoritas=[LONGA])
        saida, texto = self.assistente(["1", "3", "S", "S"], [item])
        self.assertEqual(saida, 0, texto)
        self.assertEqual(self.estado()["itens"][2]["musica"]["db"], -40)
        self.assertIn("Não há itens para o robô", self.assistente(["1"], [item])[1])

    def test_assistente_interrompido(self):
        """A revisão interrompida volta; a inclusão que o titular viu no TikTok não é enviada de novo."""
        def parar(*_):
            raise KeyboardInterrupt
        self.revisao(["musica"])
        item = self.item("R-1")
        with mock.patch.object(t.Estudio, "abrir_sons", parar), self.assertRaises(KeyboardInterrupt):
            self.assistente(["1", "1", "1", "S", "S"], [item])
        saida, texto = self.assistente(["1", "S", "1", "1", "S", "S"], [item])
        self.assertEqual(saida, 0, texto)
        self.assertEqual(self.estado()["itens"][2]["musica"]["db"], -40)
        self.ordem.update(tipo="INCLUSAO")
        for campo in ("draft_id", "correcoes"):
            del self.ordem[campo]
        self.montar()
        with mock.patch.object(t.Estudio, "abrir_sons", parar), self.assertRaises(KeyboardInterrupt):
            self.assistente(["1", "1", "1", "S", "S"], [self.item("L-1")])
        texto = self.assistente(["1", "S", "S"], [self.item("L-1")])[1]
        self.assertIn("confira você no TikTok", texto)

    def test_assistente_ensaio_sem_a_pasta(self):
        self.revisao(["musica"])
        item = self.item("R-1")
        item["ordem"]["pasta"] = str(self.raiz / "sumiu")
        saida, texto = self.assistente(["1", "E", "1", "S", "S"], [item])
        self.assertEqual(saida, 1)
        self.assertIn("Google Drive está aberto", texto)

    def test_revisao_com_horario_vencido_nao_fala_da_data(self):
        self.revisao(["musica"], data=None, hora=None)
        r, saida = self.rodar(slot=(datetime.now(p.BRASILIA) + timedelta(minutes=5)).isoformat())
        self.assertEqual(saida, 0, r.get("erro"))
        self.assertNotIn("HORARIO_VENCIDO", r["codigos"])
        self.assertFalse(any("sem data programada" in x for x in r["pendencias"]))

    def test_assistente_arquivo_trocado(self):
        (Path(self.ordem["pasta"]) / p.AUDITORIA).write_text(json.dumps({"mp4_sha256": "0" * 64}), encoding="utf-8")
        saida, texto = self.assistente(["1", "1", "1", "S", "S", "N"], [self.item("L-1")])
        self.assertEqual(saida, 1, texto)
        self.assertNotIn("envios", self.estado())
        saida, texto = self.assistente(["1", "1", "1", "S", "S", "S"], [self.item("L-1")])
        self.assertEqual(saida, 0, texto)

    def test_volume_aplicado_com_tab(self):
        self.montar(falha="so_tab")
        self.assertEqual(self.rodar()[1], 0)
        self.assertEqual(self.estado()["itens"][0]["musica"]["db"], -40)

    def test_lote_exige_piloto_do_dia(self):
        self.falhou("PILOTO_NECESSARIO", "PILOTO", modo="LOTE")
        self.assertEqual(self.rodar()[1], 0)
        self.montar()
        registro = p.Diario(self.raiz).itens / "T-1.json"
        registro.unlink()
        self.assertEqual(self.rodar(modo="LOTE", ordem_id="T-2")[1], 0)

    # --- conta e tela
    def test_conta_e_bloqueios(self):
        for mudanca, trecho in (({"conta": "@teste2"}, "Conta errada"), ({"falha": "captcha"}, "pediu verificação"),
                                ({"falha": "sem_menu"}, "menu do perfil"), ({"falha": "contagem_errada"}, "a tela anuncia"),
                                ({"itens": [rascunho("Escorredor de louça", "257251100001")]}, "pausados")):
            with self.subTest(trecho):
                self.montar(**mudanca)
                r, saida = self.rodar()
                self.assertEqual(saida, 2)
                self.assertIn(trecho.lower(), r["erro"]["motivo"].lower())
                self.assertNotIn("envios", self.estado())

    def test_clique_proibido(self):
        estudio = t.Estudio(self.cfg, "@teste", self.pagina, self.raiz)
        self.pagina.set_content('<button id=a>Agendar</button><button id=b>Descartar</button><button id=c>Substituir</button><button id=f>Continuar</button><button id=g>+ Adicionar</button>'
                                '<div id=d><button data-e2e="post_video_button"><i id=e>Ok</i></button></div>')
        for alvo in "abcdefg":
            with self.assertRaises(t.Parar):
                estudio.clicar(self.pagina.locator(f"#{alvo}"))

    def test_pausado_nunca_abre(self):
        estudio = t.Estudio(self.cfg, "@teste", self.pagina, self.raiz)
        titulos = estudio.rascunhos()
        with self.assertRaisesRegex(t.Parar, "pausado"):
            estudio.abrir_rascunho(1, titulos[1])

    # --- revisão
    def test_simulacao_nao_altera(self):
        self.revisao(["descricao", "capa", "musica", "volume", "horario"], hora="10:00", ia=False)
        antes = self.estado()
        r, saida = self.rodar(gravar=False)
        self.assertEqual((saida, r["codigos"][-1]), (0, "SIMULADO_OK"), r.get("erro"))
        self.assertEqual(self.estado(), antes)

    def test_revisao_so_do_que_foi_pedido(self):
        self.revisao(["musica"], hora="10:00", ia=False)
        r, saida = self.rodar()
        self.assertEqual(saida, 0, r.get("erro"))
        item = self.estado()["itens"][2]
        self.assertEqual((item["musica"]["db"], item["hora"], item["ia"], item["capa"], item["id"]),
                         (-40, "10:00", False, "antiga", "257251100003"))
        self.assertNotIn("envios", self.estado())

    def test_revisao_da_descricao(self):
        velho = "Cola velha que o titular mandou trocar hoje"
        self.revisao(["descricao"], texto=velho, ordem={"trecho_atual": velho})
        r, saida = self.rodar()
        self.assertEqual(saida, 0, r.get("erro"))
        self.assertEqual(self.estado()["itens"][2]["descricao"].rstrip(), DESCRICAO)
        self.assertIn("PENDENTE_MUSICA_HUMANA", r["codigos"])

    def test_revisao_com_musica_existente(self):
        musica = {"nome": "Escolhida pelo titular", "id": "7", "db": -20}
        self.revisao(["musica"], musica=musica)
        r, saida = self.rodar()
        self.assertEqual((saida, self.estado()["itens"][2]["musica"]), (0, musica), r.get("erro"))
        self.assertIn("CONFERIDO_SEM_MUDANCA", r["codigos"])
        self.revisao(["volume"], musica=musica)
        r, saida = self.rodar(ordem_id="T-2")
        self.assertEqual((saida, self.estado()["itens"][2]["musica"]["db"]), (0, -40), r.get("erro"))

    def test_revisao_de_quem_nao_esta_na_lista(self):
        self.revisao(["musica"], texto="Outro texto completamente diferente")
        self.falhou("PULADO_NAO_ESTA_EM_RASCUNHOS", "nenhum rascunho", saida=1)
        self.revisao(["musica"])
        self.falhou("RECONCILIACAO_NECESSARIA", "não o 257251100008", ordem_id="T-3", draft_id="257251100008")

    # --- achados da revisão de 29/12/2026
    def test_so_conferir_aponta_o_que_esta_errado(self):
        self.revisao([], texto=DESCRICAO.replace("\n\n", ""), ia=False, hora="10:00", original=-9)
        r, saida = self.rodar()
        self.assertEqual(saida, 0, r.get("erro"))
        self.assertEqual(r["codigos"], ["CONFERIDO_SEM_MUDANCA", "DESCRICAO_DIFERENTE", "HORARIO_DIFERENTE",
                                        "MARCACOES_DIFERENTES", "PENDENTE_MUSICA_HUMANA"])
        self.assertNotIn("salvamentos", self.estado())

    def test_hashtags_coladas_sao_corrigidas(self):
        self.revisao(["descricao"], texto=DESCRICAO.replace(" #", "#"))
        self.assertEqual(self.rodar()[1], 0)
        self.assertEqual(self.estado()["itens"][2]["descricao"].rstrip(), DESCRICAO)

    def test_volume_que_nao_ficou(self):
        self.revisao(["volume"], musica={"nome": "Do titular", "id": "7", "db": -10}, falha="perde_volume")
        self.falhou("RASCUNHO_SALVO", "volume", salvou=True)

    def test_faixa_trocada(self):
        self.montar(falha="troca_faixa")
        self.assertNotIn("MUSICA_VALIDADA", self.falhou("ERRO", "Intrusa", salvou=True)["codigos"])

    def test_data_errada_nao_libera_lote(self):
        self.montar(falha="data_errada")
        self.falhou("ERRO", "2027, 5, 5", salvou=True)
        self.assertFalse((self.raiz / "homologacao.json").exists())

    def test_piloto_sem_musica_nao_libera_lote(self):
        self.montar(favoritas=[])
        self.assertEqual(self.rodar()[1], 0)
        self.assertFalse((self.raiz / "homologacao.json").exists())

    def test_capa_perdida_no_editor_de_audio(self):
        self.montar(falha="perde_capa")
        r, saida = self.rodar()
        self.assertEqual(saida, 0, r.get("erro"))
        self.assertTrue(self.estado()["itens"][0]["capa"].startswith("CAPA.png"))
        self.revisao(["musica"], falha="perde_capa")
        self.assertIn("CAPA_ALTERADA", self.rodar(ordem_id="T-2")[0]["codigos"])

    def test_quadro_automatico_nao_passa_por_capa(self):
        self.montar(falha="capa_lenta")
        r, saida = self.rodar()
        self.assertEqual(saida, 0, r.get("erro"))
        self.assertTrue(self.estado()["itens"][0]["capa"].startswith("CAPA.png"))

    def test_ensaio_percebe_audio_salvo_sozinho(self):
        self.revisao(["volume"], musica={"nome": "Do titular", "id": "7", "db": -10}, falha="autosalva")
        self.falhou("ERRO", "alterou o rascunho", gravar=False)

    def test_cota_esgotada_ainda_salva(self):
        self.montar(falha="sem_cota")
        r, saida = self.rodar()
        self.assertEqual(saida, 0, r.get("erro"))
        self.assertIn("LIMITE_10_DIA_ATINGIDO", r["codigos"])

    def test_fecha_aviso_de_novidade(self):
        for n, falha in enumerate(("novidade", "novidade_tarde")):
            with self.subTest(falha):
                self.revisao(["musica"], falha=falha)
                r, saida = self.rodar(ordem_id=f"T-{n}")
                self.assertEqual(saida, 0, r.get("erro"))
                self.assertTrue(any("Novos recursos de edição" in a for a in r["avisos"]), r["avisos"])
                self.assertEqual(self.estado()["itens"][2]["musica"]["db"], -40)

    def test_sem_data_se_o_calendario_mudar(self):
        self.montar(falha="calendario_mudou")
        r, saida = self.rodar()
        self.assertEqual(saida, 0, r.get("erro"))
        self.assertIn("SEM_DATA", r["codigos"])
        self.assertIn("RASCUNHO_SALVO", r["codigos"])
        self.assertIsNone(self.estado()["itens"][0]["data"])
        self.assertTrue(any("marque você" in x for x in r["pendencias"]))

    def test_horario_ocupado(self):
        meses = "jan fev mar abr mai jun jul ago set out nov dez".split()
        self.montar(publicadas=[{"titulo": "Caixa de som Kapbom TWS", "data":
                                 f"{AMANHA.day} de {meses[AMANHA.month - 1]} de {AMANHA.year}, 19:30 (GMT-3) Sao Paulo"}])
        r, saida = self.rodar()
        self.assertEqual(saida, 1)
        self.assertIn("já está ocupado nesta conta por 'Caixa de som Kapbom", r["erro"]["motivo"])
        self.assertEqual(len(self.estado()["itens"]), 2)

    NOVIDADE = {"texto": "Novos recursos de edição adicionados ao Studio", "botao": "Entendi"}

    def test_aviso_em_qualquer_momento(self):
        """O aviso pode aparecer entre dois passos: no mouse sobre a capa, com papel de diálogo, com caixinha de marcar."""
        for n, aviso in enumerate(({"ms": 300}, {"ms": 900}, {"ms": 300, "papel": 1}, {"ms": 1, "papel": 1, "xis": 1},
                                   {"ms": 600, "texto": "Recursos exclusivos <input type=checkbox> não mostrar novamente"})):
            with self.subTest(aviso):
                self.montar(aviso={**self.NOVIDADE, **aviso})
                r, saida = self.rodar(ordem_id=f"T-{n}")
                self.assertEqual(saida, 0, r.get("erro"))
                self.assertEqual(self.estado().get("clicou_aviso"), "Entendi")
                self.assertTrue(any("fechei um aviso" in a for a in r["avisos"]))
                p.Diario(self.raiz).liberar("@teste", "INCLUSAO", "teste")
                self.setUp()

    def test_aviso_desconhecido_espera_o_titular(self):
        for n, papel in enumerate((0, 1)):
            with self.subTest(papel):
                self.cfg["tempos_s"]["titular"] = 5
                self.montar(aviso={**self.NOVIDADE, "botao": "Experimentar", "ms": 300, "papel": papel})
                falas = []

                def titular(texto):
                    falas.append(texto)
                    if texto:
                        self.pagina.evaluate("setTimeout(() => document.querySelector('#aviso').remove(), 1200)")
                plano = p.preparar({**self.ordem, "ordem_id": f"T-{n}"}, self.cfg)
                estudio = t.Estudio(self.cfg, "@teste", self.pagina, self.raiz)
                estudio.titular = titular
                r, saida = abu.Execucao(self.cfg, plano, estudio, p.Diario(self.raiz), "pacote").executar()
                self.assertEqual(saida, 0, r.get("erro"))
                self.assertIn("Novos recursos", falas[0])
                self.assertIsNone(falas[1])
                self.assertGreater(estudio.pausado, 1)
                self.assertNotIn("clicou_aviso", self.estado())
                self.setUp()

    def test_digitar_nao_aciona_botao_de_aviso(self):
        self.cfg["ritmo_digitacao_ms"] = 15
        for ms in (1500, 2000, 2600):
            with self.subTest(ms):
                self.montar(aviso={"texto": "Aceite os novos termos", "botao": "Aceitar e ativar", "ms": ms, "foco": 1, "papel": 1})
                self.rodar(ordem_id=f"T-{ms}")
                self.assertNotIn("clicou_aviso", self.estado())
                p.Diario(self.raiz).liberar("@teste", "INCLUSAO", "teste")
                self.setUp()
                self.cfg["ritmo_digitacao_ms"] = 15

    def test_nunca_fecha_aviso_serio(self):
        for aviso in ({"texto": "By continuing you agree to the updated Terms of Service", "botao": "Got it"},
                      {"texto": "Your draft will be deleted permanently", "botao": "OK"},
                      {"texto": "Sair do editor? As alterações não salvas serão perdidas", "botao": "OK", "xis": 1},
                      {"texto": "Tudo certo por aqui", "botao": "OK", "xis": 1},
                      {"texto": "Aceite os novos termos <button>Recusar</button>", "botao": "OK", "rodape": 1},
                      {"texto": "Novo recurso", "botao": "Ativar"}):
            with self.subTest(aviso):
                self.revisao(["musica"])
                self.pagina.evaluate("a => { const e = JSON.parse(localStorage.estado); e.aviso = a; localStorage.estado = JSON.stringify(e); }",
                                     {**aviso, "ms": 1})
                estudio = t.Estudio(self.cfg, "@teste", self.pagina, self.raiz)
                titulos = estudio.rascunhos()
                with contextlib.suppress(t.FalhaNoItem):
                    estudio.abrir_rascunho(2, titulos[2])
                self.pagina.locator("[data-e2e=guia]").wait_for(timeout=1000)
                with contextlib.suppress(t.FalhaNoItem):
                    estudio.conferir_tela()
                self.assertEqual(self.pagina.locator("[data-e2e=guia]").count(), 1)
                self.assertNotIn("clicou_aviso", self.estado())

    def test_aviso_que_pede_decisao_para(self):
        self.revisao(["musica"], falha="aviso_serio")
        r = self.falhou("ERRO", "aceita os novos termos")
        self.assertFalse(any("fechei um aviso" in a for a in r["avisos"]))

    def test_tela_coberta(self):
        self.parada("coberta", "Conheça as novidades")

    def test_tempo_esgotado_nao_salva(self):
        self.cfg["tempo_maximo_s"] = 300
        self.falhou("NAO_ENVIADO", "Não há tempo")

    def test_horario_vence_no_meio(self):
        original = abu.Execucao.resultado_das_verificacoes

        def atrasar(execucao, lidos):
            execucao.momento = datetime.now(p.BRASILIA) + timedelta(minutes=5)
            return original(execucao, lidos)
        with mock.patch.object(abu.Execucao, "resultado_das_verificacoes", atrasar):
            self.falhou("HORARIO_VENCIDO", "nada foi salvo")

    def test_palavra_comum_na_legenda_e_na_faixa(self):
        velho = "Ideal para substituir e apagar a antiga"
        self.revisao(["descricao", "musica"], texto=velho, ordem={"trecho_atual": velho},
                     favoritas=[{"id": "5", "nome": "Post Sunrise", "tempo": "00:40"}])
        r, saida = self.rodar()
        self.assertEqual(saida, 0, r.get("erro"))

    def test_disco_recusa_o_registro(self):
        with mock.patch.object(p.Diario, "anotar", side_effect=[None, None, PermissionError("em uso")]):
            r, saida = self.rodar()
        self.assertEqual((saida, r["sucesso"]), (2, False))
        self.assertIn("RASCUNHO_SALVO", r["codigos"])

    # --- partes sem tela
    def test_leituras(self):
        agora = datetime(2026, 12, 29, 10, 0, tzinfo=p.BRASILIA)
        self.assertEqual(t.ler_data("3 de jan de 2027"), (2027, 1, 3))
        self.assertEqual(t.data_da_publicacao("28 de dez, 21:30 (GMT-3) Sao Paulo", agora).year, 2026)
        self.assertEqual(t.data_da_publicacao("2 de jan, 09:00", agora).year, 2027)
        self.assertEqual((t.segundos_da_faixa("00:30 · TikTok"), t.segundos_da_faixa("01:02:03")), (30, 3723))
        self.assertEqual(t.classificar("Nenhum problema encontrado. Pode ser removido se violar"), t.PASS)
        for texto in ("Você pode fazer até 10 verificações por dia", "Verificaremos se há possíveis violações",
                      "Se houver problemas de direitos autorais encontrados, avisaremos"):
            self.assertIsNone(t.classificar(texto))
        for texto, esperado in (
                ("Detectamos problemas de direitos autorais", t.PROBLEMA),
                ("Possível violação de direitos autorais detectada", t.PROBLEMA),
                ("Problema de direitos autorais detectado. O som pode ser silenciado se for publicado.", t.PROBLEMA),
                ("Não foi possível concluir a verificação. Tente novamente.", t.ERRO_VERIF),
                ("Não é possível verificar: você atingiu o limite diário de verificações.", t.LIMITE)):
            self.assertEqual(t.classificar(texto), esperado, texto)
        self.assertEqual(t.repetido_em_48h("Adesivo LED para colar na base de copos", agora, "Adesivo LED para Copo", agora), "parecido")
        self.assertIsNone(t.repetido_em_48h("Adesivo de parede", agora, "Adesivo LED para Copo", agora))

    def test_trava(self):
        with abu.Trava(self.raiz / "robo.lock"), self.assertRaises(t.Parar):
            abu.Trava(self.raiz / "robo.lock").__enter__()

    def test_entrar(self):
        abu.entrar(self.pagina, self.cfg, "@teste", self.raiz, aguardar=lambda _: "")


if __name__ == "__main__":
    unittest.main()
