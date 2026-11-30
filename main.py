import argparse
from functools import partial
import sys
import time
from types import SimpleNamespace

try:
    import YanAPI
except ImportError as erro:
    YanAPI = None
    ERRO_IMPORTACAO = str(erro)

PRAZO_HTTP = (3, 8)
SERVOS_BRACO_DIREITO = [
    "RightShoulderRoll",
    "RightShoulderFlex",
    "RightElbowFlex",
]

# Ajuste estes valores conforme o comportamento fisico do seu robo
ANGULOS_CIMA = {
    "RightShoulderRoll": 0,
    "RightShoulderFlex": 180,
    "RightElbowFlex": 90,
}

ANGULOS_FRENTE = {
    "RightShoulderRoll": 90,
    "RightShoulderFlex": 45,
    "RightElbowFlex": 90,
}


def inicializar_api(robot_ip=None):
    import requests

    YanAPI.yan_api_init(robot_ip or "127.0.0.1")
    YanAPI.requests = SimpleNamespace(
        get=partial(requests.get, timeout=PRAZO_HTTP),
        post=partial(requests.post, timeout=PRAZO_HTTP),
        put=partial(requests.put, timeout=PRAZO_HTTP),
        delete=partial(requests.delete, timeout=PRAZO_HTTP),
    )


def ler_angulos():
    resposta = YanAPI.get_servos_angles(SERVOS_BRACO_DIREITO)
    print("[LEITURA] get_servos_angles -> {}".format(resposta), flush=True)
    return resposta


def mover_braco(angulos, rotulo, runtime_ms=800):
    print("[MOVER -> {}] {} (runtime={}ms)".format(rotulo, angulos, runtime_ms), flush=True)
    resposta = YanAPI.set_servos_angles(angulos, runtime=runtime_ms)
    print("[RESPOSTA] set_servos_angles -> {}".format(resposta), flush=True)
    time.sleep(max(runtime_ms / 1000.0 + 0.2, 0.4))
    ler_angulos()


def _ler_inteiro(prompt, minimo=0, maximo=180):
    valor_str = input(prompt).strip()
    valor = int(valor_str)
    if valor < minimo or valor > maximo:
        raise ValueError("O angulo deve estar entre {} e {}.".format(minimo, maximo))
    return valor


def definir_angulos_manuais():
    roll = _ler_inteiro("RightShoulderRoll (0-180): ")
    flex = _ler_inteiro("RightShoulderFlex (0-180): ")
    elbow = _ler_inteiro("RightElbowFlex (0-180): ")
    return {
        "RightShoulderRoll": roll,
        "RightShoulderFlex": flex,
        "RightElbowFlex": elbow,
    }


def menu_teste_braco():
    while True:
        print("\n=== TESTE DO BRACO DIREITO (YANSHEE) ===")
        print("1 - Mover para CIMA (confirmado)")
        print("2 - Mover para FRENTE (negado)")
        print("3 - Ler angulos atuais")
        print("4 - Definir angulos manualmente e mover")
        print("0 - Sair")
        try:
            opc = input("Escolha: ").strip()
        except (EOFError, KeyboardInterrupt):
            print("\nA sair...")
            break

        try:
            if opc == "1":
                mover_braco(ANGULOS_CIMA, "CIMA")
            elif opc == "2":
                mover_braco(ANGULOS_FRENTE, "FRENTE")
            elif opc == "3":
                ler_angulos()
            elif opc == "4":
                angulos = definir_angulos_manuais()
                mover_braco(angulos, "MANUAL")
            elif opc == "0":
                break
            else:
                print("Opcao invalida.")
        except Exception as erro:
            print("[ERRO]:", erro, flush=True)


def main():
    parser = argparse.ArgumentParser(description="Teste isolado do braco direito no Yanshee")
    parser.add_argument("--ip", default="127.0.0.1", help="IP do robo (padrao: 127.0.0.1)")
    args = parser.parse_args()

    if YanAPI is None:
        print("[ERRO] Falha ao importar YanAPI: {}".format(ERRO_IMPORTACAO), file=sys.stderr)
        return 1

    inicializar_api(args.ip)
    ler_angulos()
    menu_teste_braco()
    return 0


if __name__ == "__main__":
    sys.exit(main())
