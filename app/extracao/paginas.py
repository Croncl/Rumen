"""Seleção de páginas ('1-5,8,12-20')."""


def parse_paginas(texto: str) -> list:
    """
    Converte uma string de seleção de páginas em lista de índices base-0.

    Formatos aceitos: '1', '1,3,5', '1-10', '1-5,8,12-20'
    Lança ValueError se o formato for inválido.
    """
    indices = []
    for parte in texto.split(","):
        parte = parte.strip()
        if not parte:
            continue
        if "-" in parte:
            partes = parte.split("-", 1)
            a, b = partes[0].strip(), partes[1].strip()
            if not a.isdigit() or not b.isdigit():
                raise ValueError(
                    f"Intervalo inválido: '{parte}'. Use números, ex: '1-10'."
                )
            indices.extend(range(int(a) - 1, int(b)))
        else:
            if not parte.isdigit():
                raise ValueError(
                    f"Página inválida: '{parte}'. Use números, ex: '1,5,10' ou '1-20'."
                )
            indices.append(int(parte) - 1)
    return sorted(set(indices))
