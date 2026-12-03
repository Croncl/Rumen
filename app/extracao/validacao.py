"""Validação de texto extraído: detecta encoding/fonte corrompidos."""

import re


def eh_texto_valido(texto: str, min_caracteres: int = 30) -> bool:
    """
    Detecta se o texto extraído é legível ou se está corrompido
    (encoding/fonte errada — típico de PDFs do Portal da Transparência).
    
    Retorna True se o texto parece legível, False se parece lixo.
    """
    if not texto:
        return False
    
    # Remove espaços em branco
    limpo = re.sub(r'\s+', '', texto)
    if len(limpo) < min_caracteres:
        return False
    
    # Conta caracteres válidos (letras, números, pontuação, acentos latinos)
    chars_validos = 0
    for c in limpo:
        code = ord(c)
        # Letras ASCII, números, pontuação comum
        if 32 <= code <= 126:
            chars_validos += 1
        # Letras acentuadas latinas (Português, Espanhol, etc.)
        elif 192 <= code <= 255 and code not in [215, 247]:
            chars_validos += 1
        # Caracteres Unicode comuns (citações, travessões, elipse, etc.)
        elif 0x2000 <= code <= 0x206F:
            chars_validos += 1
        # Símbolos monetários e outros comuns
        elif c in "€£¥¢₹₽₩₪₱₦₵₡₲₴₸₺₼₽₾₿":
            chars_validos += 1
    
    proporcao = chars_validos / len(limpo)
    
    # Se menos de 75% dos caracteres são válidos, provavelmente é lixo
    return proporcao >= 0.75


def validar_resultado_texto(resultado: dict) -> tuple:
    """
    Valida o dicionário de texto extraído.
    Retorna (eh_valido, proporcao_media, paginas_validas).
    """
    if not resultado:
        return False, 0.0, 0
    
    textos_validos = 0
    total_proporcao = 0.0
    total_paginas = 0
    
    for pag, texto in resultado.items():
        if not texto or len(texto.strip()) < 10:
            continue
        total_paginas += 1
        
        limpo = re.sub(r'\s+', '', texto)
        if len(limpo) < 10:
            continue
        
        chars_validos = sum(1 for c in limpo if (
            32 <= ord(c) <= 126 or 
            (192 <= ord(c) <= 255 and ord(c) not in [215, 247]) or
            0x2000 <= ord(c) <= 0x206F
        ))
        proporcao = chars_validos / len(limpo)
        total_proporcao += proporcao
        
        if proporcao >= 0.75:
            textos_validos += 1
    
    if total_paginas == 0:
        return False, 0.0, 0
    
    media = total_proporcao / total_paginas
    return media >= 0.75, media, textos_validos
