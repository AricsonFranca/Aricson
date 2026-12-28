"""Testes contra uma imitação local do TikTok Studio. Não acessam o TikTok."""
import functools
import http.server
import json
import os
import sys
import tempfile
import threading
import unittest
from pathlib import Path

from playwright.sync_api import sync_playwright

AQUI = Path(__file__).resolve().parent
sys.path.insert(0, str(AQUI.parent))
import abu as rm

A = {"id": "101", "nome": "Faixa A", "tempo": "00:41"}
A_LONGA = {"id": "102", "nome": "Faixa A", "tempo": "01:23"}  # mesmo nome, outra faixa
B = {"id": "103", "nome": "Faixa B", "tempo": "00:30"}
OUTRA = {"id": "104", "nome": "Outra", "tempo": "00:30"}


class Silencioso(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *_):
        pass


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
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.cfg = rm.ler_json(AQUI.parent / "config.exemplo.json")
        self.cfg.update(url_rascunhos=f"http://127.0.0.1:{self.srv.server_port}/estudio_falso.html",
                        faixas=[{"nome": "Faixa A", "id": "101"}, {"nome": "Faixa B", "id": "103"}], contas={"@teste": {"navegador": None, "pausados": ["Pausado"]}},
                        espera_ms=1500, espera_editor_ms=20, espera_salvar_ms=1500, espera_menu_ms=300,
                        espera_rolagem_ms=20, pausa_entre_itens_ms=0)
        self.pagina = self.nav.new_context().new_page()
        self.addCleanup(self.pagina.context.close)
        self.preparar()

    def preparar(self, **mudancas):
        estado = {"conta": "@teste", "falha": "", "faixas": [OUTRA, A_LONGA, A, B],
                  "itens": [{"titulo": t, "original": 0} for t in ("Escorredor", "Bandeja", "Pausado X")]}
        estado.update(mudancas)
        self.pagina.goto(self.cfg["url_rascunhos"])
        self.pagina.evaluate("e => localStorage.estado = e", json.dumps(estado))

    def estado(self):
        return json.loads(self.pagina.evaluate("localStorage.estado"))

    def rodar(self, **k):
        return rm.executar(self.cfg, "@teste", self.pagina, self.tmp.name, **k)

    def test_simulacao_nao_altera(self):
        r = self.rodar(rascunho="Escorredor")
        self.assertEqual(r["itens"][0]["status"], "SIMULADO_OK")
        self.assertEqual(r["itens"][0]["id"], "257251100000")
        self.assertNotIn("salvamentos", self.estado())
        self.assertNotIn("musica", self.estado()["itens"][0])

    def test_simulacao_que_salva_e_denunciada(self):
        self.preparar(falha="cancelar_salva")
        r = self.rodar(rascunho="Escorredor")
        self.assertIn("alterou o rascunho", r["itens"][0]["motivo"])

    def test_faixa_fora_do_uso_comercial(self):
        self.preparar(faixas=[dict(A, comercial=False)])
        r = self.rodar(rascunho="Bandeja", gravar=True)
        self.assertIn("Nenhuma faixa autorizada", r["itens"][0]["motivo"])
        self.assertNotIn("salvamentos", self.estado())

    def test_musica_mais_longa_que_o_video_nao_salva(self):
        self.preparar(falha="musica_longa")
        r = self.rodar(rascunho="Bandeja", gravar=True)
        self.assertIn("mais longa", r["itens"][0]["motivo"])
        self.assertNotIn("salvamentos", self.estado())

    def test_sem_menu_do_perfil_nao_segue(self):
        self.preparar(falha="sem_menu")
        with self.assertRaisesRegex(rm.Parar, "menu do perfil"):
            self.rodar(todos=True)

    def test_tempo_do_lote(self):
        rm.gravar_json(Path(self.tmp.name) / "homologacao.json", {"@teste": {}})
        self.cfg["tempo_maximo_lote_s"] = 0
        r = self.rodar(todos=True, gravar=True)
        self.assertEqual((len(r["itens"]), r["nao_processados"], r["sucesso"]), (1, ["Bandeja"], True))

    def test_grava_e_comprova(self):
        r = self.rodar(rascunho="escorredor", gravar=True)
        self.assertTrue(r["sucesso"], r)
        self.assertEqual(r["itens"][0]["status"], "MUSICA_VALIDADA")
        e = self.estado()
        self.assertEqual(e["itens"][0]["musica"], {"nome": "Faixa A", "id": "101", "db": -40})
        self.assertEqual(e["itens"][0]["original"], 0)
        self.assertNotIn("publicou", e)
        self.assertTrue(Path(r["arquivo"]).exists())

    def test_lote_exige_prova_e_preserva_pausado(self):
        with self.assertRaisesRegex(rm.Parar, "Antes do lote"):
            self.rodar(todos=True, gravar=True)
        self.rodar(rascunho="Escorredor", gravar=True)
        r = self.rodar(todos=True, gravar=True)
        self.assertEqual([i["status"] for i in r["itens"]], ["MUSICA_VALIDADA"])  # o já pronto não repete
        self.assertNotIn("musica", self.estado()["itens"][2])
        self.assertEqual(self.estado()["salvamentos"], 2)

    def test_lotes_seguidos_avancam(self):
        self.preparar(itens=[{"titulo": t, "original": 0} for t in ("A1", "B1", "C1", "Pausado X")])
        rm.gravar_json(Path(self.tmp.name) / "homologacao.json", {"@teste": {}})
        feitos = [[i["titulo"] for i in self.rodar(todos=True, gravar=True, limite=1)["itens"]] for _ in range(4)]
        self.assertEqual(feitos, [["A1"], ["B1"], ["C1"], []])

    def test_pausado_nao_reconhecido_impede_o_lote(self):
        self.cfg["contas"]["@teste"]["pausados"].append("Outro nome")
        with self.assertRaisesRegex(rm.Parar, "Outro nome"):
            self.rodar(todos=True)

    def test_pausado_recusado(self):
        with self.assertRaisesRegex(rm.Parar, "pausado"):
            self.rodar(rascunho="Pausado", gravar=True)

    def test_volume_diferente_so_relata(self):
        self.preparar(itens=[{"titulo": "A", "original": 0, "musica": {"nome": "X", "db": -10}}])
        r = self.rodar(rascunho="A", gravar=True)
        self.assertEqual(r["itens"][0]["status"], "JA_TEM_MUSICA_VOLUME_DIFERENTE")
        self.assertNotIn("salvamentos", self.estado())

    def test_faixa_reserva(self):
        self.preparar(faixas=[B])
        self.assertEqual(self.rodar(rascunho="Bandeja")["itens"][0]["faixa"], "Faixa B")

    def test_faixa_nao_autorizada(self):
        self.preparar(faixas=[OUTRA, A_LONGA])
        r = self.rodar(rascunho="Bandeja", gravar=True)
        self.assertEqual(r["itens"][0]["status"], "ERRO")
        self.assertNotIn("salvamentos", self.estado())

    def test_original_fora_de_zero_nao_salva(self):
        self.preparar(itens=[{"titulo": "A", "original": -6}])
        self.assertFalse(self.rodar(rascunho="A", gravar=True)["sucesso"])
        self.assertNotIn("salvamentos", self.estado())

    def test_nao_persistiu_para_o_lote(self):
        self.preparar(falha="nao_salva")
        rm.gravar_json(Path(self.tmp.name) / "homologacao.json", {"@teste": {}})
        r = self.rodar(todos=True, gravar=True)
        self.assertFalse(r["sucesso"])
        self.assertEqual(len(r["itens"]), 1)
        self.assertEqual(r["nao_processados"], ["Bandeja"])

    def test_titulos_iguais(self):
        self.preparar(itens=[{"titulo": "A", "original": 0}] * 2)
        with self.assertRaisesRegex(rm.Parar, "2 rascunhos"):
            self.rodar(rascunho="A")

    def test_conta_errada_e_parecida(self):
        for conta in ("@outra", "@teste2"):
            self.preparar(conta=conta)
            with self.assertRaisesRegex(rm.Parar, "Conta errada"):
                self.rodar(todos=True)

    def test_verificacao_do_tiktok(self):
        self.preparar(falha="captcha")
        with self.assertRaisesRegex(rm.Parar, "verificação"):
            self.rodar(todos=True)

    def test_clique_proibido(self):
        self.pagina.set_content("<button>Programar</button>")
        robo = rm.Robo(self.cfg, "@teste", self.pagina, self.tmp.name)
        with self.assertRaisesRegex(rm.Parar, "proibido"):
            robo.clicar(self.pagina.locator("button"))

    def test_sem_calibracao(self):
        self.cfg["seletores"]["campo_db"] = rm.A_CALIBRAR
        with self.assertRaisesRegex(rm.Parar, "calibrado"):
            self.rodar(todos=True)

    def test_mapear(self):
        rm.mapear(self.pagina, self.tmp.name, "@teste", aguardar=lambda _: None)
        mapa = rm.ler_json(Path(self.tmp.name) / "mapa" / "teste" / "1_lista.json")
        self.assertTrue(mapa[0]["elementos"])

    def test_trava(self):
        caminho = Path(self.tmp.name) / "x.lock"
        for _ in range(2):  # a sobra do arquivo não bloqueia a execução seguinte
            with rm.Trava(caminho):
                with self.assertRaises(rm.Parar):
                    rm.Trava(caminho).__enter__()

    def test_entrar(self):
        rm.entrar(self.pagina, self.cfg, "@teste", self.tmp.name, aguardar=lambda _: None)

    def test_ordem_exige_autorizacao_e_limite(self):
        cfg = Path(self.tmp.name) / "c.json"
        fila = Path(self.tmp.name) / "fila"
        (fila / "inbox").mkdir(parents=True)
        self.assertEqual(rm.main(["ordem", "--conta", "@teste", "--config", str(AQUI.parent / "config.exemplo.json"),
                                  "--todos", "--limite", "1", "--autorizado"]), 2)  # desativado por padrão
        self.cfg["ordem"].update(fila=str(fila), habilitada=True)
        self.cfg["pasta_dados"] = self.tmp.name
        rm.gravar_json(cfg, self.cfg)
        base = ["ordem", "--conta", "@teste", "--config", str(cfg), "--todos"]
        self.assertEqual(rm.main(base + ["--limite", "5"]), 2)
        self.assertEqual(rm.main(base + ["--autorizado"]), 2)
        self.assertEqual(rm.main(base + ["--autorizado", "--limite", "6"]), 2)
        self.assertEqual(list((fila / "inbox").iterdir()), [])
        self.assertEqual(rm.main(base + ["--autorizado", "--limite", "5", "--gravar"]), 0)
        ordem = rm.ler_json(next((fila / "inbox").iterdir()))
        self.assertEqual(ordem["payload"]["args"],
                         ["executar", "--conta", "@teste", "--todos", "--limite", "5", "--gravar"])


if __name__ == "__main__":
    unittest.main()
