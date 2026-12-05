"""Curated cinematography presets and creative assistant task definitions."""

from __future__ import annotations

TASK_OPTIONS: tuple[str, ...] = (
    "Proponer ideas de escena",
    "Revisar errores y claridad",
    "Continuidad de personajes",
    "Acción y movimientos de cámara",
    "Mejorar prompt para Reactor",
    "Extraer Biblia y prompt desde referencias visuales",
    "Guionizar audio y diálogo para FastH3-Omni",
)

TASK_GUIDANCE: dict[str, str] = {
    "Proponer ideas de escena": "Propón ideas concretas que avancen la historia y respeten el tono indicado.",
    "Revisar errores y claridad": "Detecta ambigüedades, contradicciones o problemas de continuidad; separa errores objetivos de preferencias.",
    "Continuidad de personajes": "Comprueba identidad, vestuario, rasgos, posición, acciones y continuidad de cada personaje.",
    "Acción y movimientos de cámara": "Sugiere acciones visuales filmables, encuadre, movimiento de cámara, luz y transición espacial coherentes.",
    "Mejorar prompt para Reactor": "Mejora el prompt para generación de video en tiempo real, priorizando una acción clara, continuidad, cámara, luz y tono.",
    "Extraer Biblia y prompt desde referencias visuales": (
        "Analiza cuidadosamente las imágenes o fotogramas clave adjuntos (personajes, vestuario, rostro, escenario, "
        "iluminación, encuadre y VFX). En 'ANÁLISIS:' entrega fichas listas para copiar en la Biblia de Personajes "
        "y Locaciones, y en 'PROMPT_REACTOR:' redacta un prompt cinematográfico fiel para recrear esa escena."
    ),
    "Guionizar audio y diálogo para FastH3-Omni": (
        "Redacta la escena integrando en un solo prompt lo que se ve, lo que se oye y las líneas habladas. "
        "Describe timbre de voz, ambiente y música dentro del propio texto."
    ),
}

# Convención obligatoria de fast-h3-omni: las referencias se nombran dentro del
# prompt como "Picture N" (imágenes, en orden) y "Audio N" (audios, en orden).
REFERENCE_NAMING_RULE = (
    "Si la escena lleva referencias adjuntas, nómbralas dentro del prompt como "
    "'Picture 1', 'Picture 2', etc. para las imágenes (en el orden en que se adjuntan) "
    "y 'Audio 1', 'Audio 2', etc. para los audios, indicando en cada caso qué papel "
    "cumple (rostro del personaje, vestuario, escenario, timbre de voz, música). "
    "No inventes referencias que no estén adjuntas."
)

CINEMATOGRAPHY_PRESETS: tuple[dict[str, object], ...] = (
    {
        "category": "Cámara",
        "items": [
            {"label": "Dolly In Lento", "snippet": "Movimiento lento de cámara dolly-in acercándose al sujeto con precisión estable."},
            {"label": "Travelling Lateral", "snippet": "Travelling lateral fluido siguiendo la acción en paralelo con fondo en paralaje."},
            {"label": "Órbita 180°", "snippet": "Cámara en órbita controlada rodeando al sujeto mientras el entorno gira en profundidad."},
            {"label": "Plano Grúa Elevado", "snippet": "Movimiento de grúa ascendente revelando la escala completa del escenario."},
            {"label": "Cámara en Mano Sutil", "snippet": "Cámara en mano orgánica con micro-vibración cinematográfica inmersiva."},
        ],
    },
    {
        "category": "Óptica",
        "items": [
            {"label": "35mm Anamórfico", "snippet": "Lente anamórfica de 35 mm con bokeh ovalado, destellos horizontales sutiles y textura fílmica."},
            {"label": "85mm Retrato", "snippet": "Teleobjetivo de 85 mm f/1.4 con profundidad de campo muy reducida y fondo suavemente desenfocado."},
            {"label": "24mm Gran Angular", "snippet": "Gran angular cinematográfico de 24 mm enfatizando geometría arquitectónica y escala espacial."},
            {"label": "Plano Secuencia", "snippet": "Toma continua sin cortes con bloqueo coreografiado de personaje y cámara."},
        ],
    },
    {
        "category": "Iluminación",
        "items": [
            {"label": "Chiaroscuro", "snippet": "Iluminación chiaroscuro de alto contraste con luz lateral rasante y sombras profundas."},
            {"label": "Hora Dorada", "snippet": "Luz cálida rasante de hora dorada con contraluz en el contorno y polvo suspendido en el aire."},
            {"label": "Neón Nocturno", "snippet": "Atmósfera nocturna húmeda iluminada por reflejos de neón cian y ámbar sobre asfalto mojado."},
            {"label": "Luz Volumétrica", "snippet": "Haces de luz volumétrica atravesando neblina ligera con profundidad atmosférica."},
        ],
    },
    {
        "category": "Atmósfera",
        "items": [
            {"label": "35mm Kodak Grain", "snippet": "Colorimetría cinematográfica de película de 35 mm, grano orgánico fino y rango dinámico natural."},
            {"label": "Sci-Fi Aeroespacial", "snippet": "Estética aeroespacial realista con superficies metálicas cepilladas, reflejos de cabina y precisión técnica."},
            {"label": "Lluvia Cinemática", "snippet": "Lluvia fina cayendo en cámara lenta iluminada a contraluz con gotas nítidas en primer plano."},
            {"label": "Silencio Tenso", "snippet": "Tono contenido y atmosférico con micro-gestos expresivos y ritmo narrativo pausado."},
        ],
    },
)
