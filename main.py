import argparse
from functools import partial
import json
import os
import sys
import time
from types import SimpleNamespace

try:
    import YanAPI
except ImportError as erro:
    YanAPI = None
    ERRO_IMPORTACAO = str(erro)

PRAZO_HTTP = (3, 8)
ARQUIVO_POSICOES = "posicoes_braco.json"
SERVOS_BRACO_DIREITO = [
    "RightShoulderRoll",
    "RightShoulderFlex",
    "RightElbowFlex",
]


def inicializar_api(robot_ip=None):
    import requests

    YanAPI.yan_api_init(robot_ip or "127.0.0.1")
    YanAPI.requests = SimpleNamespace(
        get=partial(requests.get, timeout=PRAZO_HTTP),
        post=partial(requests.post, timeout=PRAZO_HTTP),
        put=partial(requests.put, timeout=PRAZO_HTTP),
        delete=partial(requests.delete, timeout=PRAZO_HTTP),
    )


def _limitar_angulo(valor):
    return max(0, min(180, int(valor)))


def ler_angulos_atuais():
    """Le os angulos atuais dos servos do braco direito e retorna um dict."""
    resposta = YanAPI.get_servos_angles(SERVOS_BRACO_DIREITO)
    print("[LEITURA BRUTA] {}".format(resposta), flush=True)
    dados = resposta.get("data") if isinstance(resposta, dict) else None
    if not isinstance(dados, dict):
        raise RuntimeError("Nao foi possivel obter os angulos em 'data': {}".format(resposta))

    atual = {}
    for servo in SERVOS_BRACO_DIREITO:
        if servo in dados:
            atual[servo] = dados[servo]

    print("[ANGULOS ATUAIS] {}".format(json.dumps(atual)), flush=True)
    return atual


def aplicar_angulos(angulos, runtime_ms=500):
    """Envia os angulos para o braco direito e aguarda o tempo de execucao."""
    limpos = {k: _limitar_angulo(v) for k, v in angulos.items() if k in SERVOS_BRACO_DIREITO}
    print("[MOVENDO] {} (runtime={}ms)".format(limpos, runtime_ms), flush=True)
    resposta = YanAPI.set_servos_angles(limpos, runtime=runtime_ms)
    print("[RESPOSTA] {}".format(resposta), flush=True)
    time.sleep(max(runtime_ms / 1000.0 + 0.15, 0.3))
    return ler_angulos_atuais()


def carregar_posicoes():
    if not os.path.exists(ARQUIVO_POSICOES):
        return {}
    with open(ARQUIVO_POSICOES, "r", encoding="utf-8") as f:
        dados = json.load(f)
    return dados if isinstance(dados, dict) else {}


def salvar_posicoes(posicoes):
    with open(ARQUIVO_POSICOES, "w", encoding="utf-8") as f:
        json.dump(posicoes, f, indent=2, sort_keys=True)


def _ler_int(prompt):
    return int(input(prompt).strip())


def menu_controle_braco(runtime_ms=500):
    posicoes = carregar_posicoes()
    try:
        estado = ler_angulos_atuais()
    except Exception as erro:
        print("[AVISO] Falha ao ler angulos iniciais ({}), usando padrao 90.".format(erro), flush=True)
        estado = {s: 90 for s in SERVOS_BRACO_DIREITO}

    while True:
        print("\n=== CONTROLE E CAPTURA DE POSICAO - BRACO DIREITO ===")
        print("Estado atual: {}".format(estado))
        print("1 - Ajustar RightShoulderRoll")
        print("2 - Ajustar RightShoulderFlex")
        print("3 - Ajustar RightElbowFlex")
        print("4 - Definir os 3 angulos de uma vez")
        print("5 - Ler angulos atuais do robo e imprimir dict")
        print("6 - Salvar posicao atual com um nome (ex: cima, frente)")
        print("7 - Mover para uma posicao salva")
        print("8 - Listar posicoes salvas")
        print("0 - Sair")

        try:
            opc = input("Escolha: ").strip()
        except (EOFError, KeyboardInterrupt):
            print("\nSaindo...")
            break

        try:
            if opc in ("1", "2", "3"):
                mapa_servo = {
                    "1": "RightShoulderRoll",
                    "2": "RightShoulderFlex",
                    "3": "RightElbowFlex",
                }
                servo = mapa_servo[opc]
                atual_val = estado.get(servo, 90)
                print("Valor atual de {}: {}".format(servo, atual_val))
                entrada = input("Novo angulo (0-180) ou passo relativo (ex: +10, -15): ").strip()
                if entrada.startswith("+") or entrada.startswith("-"):
                    novo_val = _limitar_angulo(atual_val + int(entrada))
                else:
                    novo_val = _limitar_angulo(int(entrada))
                estado = aplicar_angulos({servo: novo_val}, runtime_ms=runtime_ms)

            elif opc == "4":
                roll = _ler_int("RightShoulderRoll (0-180): ")
                flex = _ler_int("RightShoulderFlex (0-180): ")
                elbow = _ler_int("RightElbowFlex (0-180): ")
                estado = aplicar_angulos(
                    {
                        "RightShoulderRoll": roll,
                        "RightShoulderFlex": flex,
                        "RightElbowFlex": elbow,
                    },
                    runtime_ms=runtime_ms,
                )

            elif opc == "5":
                estado = ler_angulos_atuais()

            elif opc == "6":
                estado = ler_angulos_atuais()
                nome = input("Nome da posicao (ex: cima ou frente): ").strip()
                if not nome:
                    print("Nome invalido.")
                    continue
                posicoes[nome] = dict(estado)
                salvar_posicoes(posicoes)
                print("[SALVO] '{}' -> {}".format(nome, json.dumps(posicoes[nome])), flush=True)

            elif opc == "7":
                if not posicoes:
                    print("Nenhuma posicao salva ainda.")
                    continue
                nomes = sorted(posicoes.keys())
                for idx, n in enumerate(nomes, 1):
                    print("  {} - {} -> {}".format(idx, n, posicoes[n]))
                escolha = input("Numero ou nome da posicao: ").strip()
                if escolha.isdigit() and 1 <= int(escolha) <= len(nomes):
                    chave = nomes[int(escolha) - 1]
                else:
                    chave = escolha
                if chave in posicoes:
                    estado = aplicar_angulos(posicoes[chave], runtime_ms=runtime_ms)
                else:
                    print("Posicao nao encontrada.")

            elif opc == "8":
                if not posicoes:
                    print("Nenhuma posicao salva.")
                else:
                    for chave in sorted(posicoes.keys()):
                        print("  {} = {}".format(chave, json.dumps(posicoes[chave])))

            elif opc == "0":
                break
            else:
                print("Opcao invalida.")
        except Exception as erro:
            print("[ERRO]:", erro, flush=True)


def main():
    parser = argparse.ArgumentParser(description="Mover e capturar posicoes do braco direito no Yanshee")
    parser.add_argument("--ip", default="127.0.0.1", help="IP do robo (padrao: 127.0.0.1)")
    parser.add_argument("--runtime", type=int, default=500, help="Tempo de movimento em ms (padrao: 500)")
    args = parser.parse_args()

    if YanAPI is None:
        print("[ERRO] Falha ao importar YanAPI: {}".format(ERRO_IMPORTACAO), file=sys.stderr)
        return 1

    inicializar_api(args.ip)
    menu_controle_braco(runtime_ms=max(200, min(4000, args.runtime)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
