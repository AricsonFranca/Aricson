"""Testes contra uma imitação local do TikTok Studio. Não acessam o TikTok."""
import functools
import http.server
import json
import os
import struct
import sys
import tempfile
import threading
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

from playwright.sync_api import sync_playwright

AQUI = Path(__file__).resolve().parent
sys.path[:0] = [str(AQUI.parent), str(AQUI)]
import abu  # noqa: E402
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
                                  "verificar": 3, "favoritos": 0.4, "rolar": 0.3, "reler": 0.5})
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
        self.assertEqual(t.classificar("Detectamos problemas de direitos autorais"), t.PROBLEMA)
        self.assertEqual(t.repetido_em_48h("Adesivo LED para colar na base de copos", agora, "Adesivo LED para Copo", agora), "parecido")
        self.assertIsNone(t.repetido_em_48h("Adesivo de parede", agora, "Adesivo LED para Copo", agora))

    def test_trava(self):
        with abu.Trava(self.raiz / "robo.lock"), self.assertRaises(t.Parar):
            abu.Trava(self.raiz / "robo.lock").__enter__()

    def test_entrar(self):
        abu.entrar(self.pagina, self.cfg, "@teste", self.raiz, aguardar=lambda _: "")


if __name__ == "__main__":
    unittest.main()
