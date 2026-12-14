// Las diecisiete láminas con sus efectos de movimiento (intensidades aprobadas) y el guion:
// qué lámina muestra Diogenes según lo que esté haciendo. Mismo contenido que
// skins/libro/movimiento.json y app/diogenes/gui/lamina.py.


const LAMINAS = [
  ["L01", "I", "Al sol", "El perro respira · Diógenes respira · hojas al viento", [
    sway("hojas", [300, 0, 744, 160], 1.4, 0.6, null, 1),
    G(2.5, breathe("respiración", [330, 440, 560, 680], 440, 560, 110, 80, 5.4, 2.0)),
    G(2.5, breathe("perro", [370, 810, 700, 1010], 540, 885, 130, 55, 3.6, 2.2)),
  ]],
  ["L02", "II", "Dormido en el tonel", "Llama del farol con halo · estrellas que titilan · respira bajo el manto · cipreses al viento", [
    stars("estrellas", [0, 0, 744, 370], [[0, 20, 360, 460], [548, 30, 660, 150], [520, 270, 744, 400]]),
    G(2.5, sway("cipreses", [686, 262, 744, 392], 1.4, 0.8, 392, 4)),
    G(2, breathe("respiración", [215, 560, 610, 930], 420, 690, 175, 125, 4.8, 2.4)),
    flame("llama", [56, 936, 96, 1004], 76, 972, 1046),
  ]],
  ["L03", "III", "Con el farol a pleno día", "La llama, débil a la luz del día · el borde del manto del ciudadano se mece", [
    flame("llama", [482, 276, 510, 312], 495, 297, null, 40, 0.55),
    G(1.5, sway("manto", [380, 840, 744, 1000], 1.6, 0.55, 840, 6)),
  ]],
  ["L04", "IV", "El farol ante un recién llegado", "Llama del farol · hojas de la parra sobre el muro", [
    flame("llama", [452, 402, 478, 434], 465, 420, null, 60, 0.8),
    sway("hojas", [0, 0, 190, 230], 1.5, 0.7, null, 2),
  ]],
  ["L05", "V", "Su perro vuelve", "Cipreses al viento · hojas del árbol · matorrales del fondo · pájaros en el cielo", [
    G(1.4, sway("cipreses", [425, 160, 490, 340], 1.6, 0.7, 340, 4)),
    sway("hojas", [0, 0, 330, 190], 1.5, 0.6, null, 2),
    sway("matorrales", [380, 255, 520, 365], 1.2, 0.7, 365, 7),
    birds("pájaros", [150, 0, 744, 185], 4, [], [[150, 0], [744, 0], [744, 185], [150, 185]], 115),
  ]],
  ["L06", "VI", "Cuenta las columnas del pórtico", "El bajo del manto se mece · motas de polvo", [
    G(0.8, sway("manto", [300, 700, 600, 960], 1.5, 0.6, 700, 6)),
    G(0.6, motes("motas", [180, 150, 744, 950], 70, 0.9, 1.4)),
  ]],
  ["L07", "VII", "Ordena las tablillas", "Pájaros en el hueco de cielo, por detrás de las columnas, la estatua y el templo · barba al viento", [
    birds("pájaros", [470, 10, 670, 200], 3, [], [[482, 30], [576, 0], [658, 0], [658, 170], [640, 160], [622, 140],
      [600, 160], [586, 170], [586, 215], [548, 215], [548, 184], [534, 178], [520, 184], [520, 215], [482, 215]]),
    G(0.5, sway("barba", [380, 380, 530, 560], 1.3, 0.8, 380, 6)),
  ]],
  ["L08", "VIII", "Interrumpe la lección", "Hojas de los árboles · hierba", [
    G(0.97, sway("hojas", [0, 0, 744, 330], 1.5, 0.6, null, 3)),
    G(0.97, sway("hierba", [0, 780, 744, 1116], 1.1, 0.9, 1116, 5)),
  ]],
  ["L09", "IX", "El muchacho que bebe con las manos", "Ondas donde cae el chorro · gotas entre las manos · hojas al viento", [
    sway("hojas", [268, 0, 640, 210], 1.6, 0.7, null, 3),
    G(2.39, ripples("ondas", [495, 558, 744, 615], 655, 585, 3.2)),
    G(0.74, drops("gotas", [570, 410, 610, 520], 578, 598, 422, 515)),
  ]],
  ["L10", "X", "Pide limosna a una estatua", "Hojas del árbol · ciprés · sombra de nube", [
    sway("hojas", [100, 0, 420, 300], 1.5, 0.6, null, 2),
    G(2.5, sway("ciprés", [436, 255, 486, 355], 1.2, 0.8, 355, 4)),
    cloudShadows("nubes", [0, 0, 744, 1116], 1, 16, 0.3),
  ]],
  ["L11", "XI", "Apártate, que me tapas el sol", "Hojas · cipreses", [
    sway("hojas", [0, 0, 420, 300], 1.4, 0.6, null, 2),
    G(1.9, sway("cipreses", [270, 255, 330, 390], 1.1, 0.8, 390, 4)),
  ]],
  ["L12", "XII", "Espera en el camino", "Ciprés al viento · pájaros lejanos que pasan por detrás del ciprés y de Diógenes", [
    G(2.5, sway("ciprés", [24, 10, 116, 405], 1.6, 0.6, 405, 1)),
    G(2.5, birds("pájaros", [0, 60, 744, 300], 9, [
      [[70, 0], [105, 120], [118, 260], [112, 405], [28, 405], [22, 260], [35, 120]],
      [[195, 440], [200, 330], [240, 255], [300, 232], [370, 250], [405, 320], [400, 430], [480, 470], [520, 560],
       [520, 1116], [150, 1116], [150, 520]],
    ])),
  ]],
  ["L13", "XIII", "Guarda sus pocas cosas", "La llama del farol dentro de la alforja · hojas · motas de polvo", [
    flame("llama", [504, 786, 528, 824], 515, 806, null, 55, 0.8),
    G(1.5, sway("hojas", [0, 0, 330, 200], 1.4, 0.6, null, 2)),
    motes("motas", [0, 0, 744, 1116], 50, 0.9, 1.3),
  ]],
  ["L14", "XIV", "Junto al reloj de sol", "La sombra del gnomon marca la hora real · el sol late · motas de polvo en la luz", [
    G(2.5, sunPulse("sol", [0, 236, 136, 372], 42, 343)),
    motes("motas", [0, 380, 600, 1000], 90, 1.2, 1.5),
    gnomon("sombra", [520, 556, 744, 650], [633, 603], 110, 44,
           [[633, 604], [660, 593], [704, 594], [730, 633], [700, 626], [646, 613]]),
  ]],
  ["L15", "XV", "Compara dos calaveras", "Ciprés al viento · pájaros que cruzan el cielo por detrás del ciprés y de la cabeza", [
    G(1.5, sway("ciprés", [40, 0, 200, 300], 1.5, 0.6, 300, 4)),
    G(1.55, birds("pájaros", [0, 30, 744, 190], 5, [
      [[96, 0], [154, 0], [162, 40], [168, 80], [178, 130], [192, 180], [200, 230], [200, 320], [30, 320], [36, 200], [44, 140], [56, 90], [74, 50]],
      [[224, 320], [222, 220], [230, 185], [250, 158], [280, 136], [315, 124], [350, 126], [382, 140], [408, 162], [424, 190], [432, 220], [434, 320]],
    ], [[0, 0], [744, 0], [744, 230], [0, 230]])),
  ]],
  ["L16", "XVI", "Enciende un farol con el suyo", "La llama de su farol · la llama de la varilla que pasa al otro · el bajo del manto se mece", [
    G(0.5, flame("llama", [200, 600, 280, 680], 240, 640, null, 60, 0.8)),
    G(0.5, flame("llama de la varilla", [592, 472, 612, 494], 602, 484, null, 35, 0.6)),
    G(1.5, sway("manto", [130, 750, 500, 940], 1.5, 0.55, 750, 6)),
  ]],
  ["L17", "XVII", "Examina monedas en la mesa de cambista", "Motas de polvo en la luz", [
    motes("motas", [0, 0, 744, 1116], 60, 0.9, 1.3),
  ]],
];

// Guion: momento del programa -> lámina, estado y pie (como el panel de app/diogenes/gui/lamina.py).
// progreso: el trabajo tiene avance medible y la lámina se va imprimiendo con él.
const GUION = [
  { id: "reposo", momento: "Reposo de día", lam: "L01", estado: "En reposo", pie: "Todo catalogado",
    porque: "Nada que hacer: Diógenes toma el sol." },
  { id: "noche", momento: "Reposo de noche o tras 10 min sin actividad", lam: "L02", estado: "En reposo",
    pie: "Sin trabajos en marcha", porque: "Duerme en el tonel con el farol encendido." },
  { id: "buscar", momento: "Búsqueda por contenido visual", lam: "L03", estado: "Buscando", pie: "",
    porque: "«Busco a un hombre»: el farol a pleno día." },
  { id: "nuevo", momento: "Disco nuevo conectado", lam: "L04", estado: "Disco nuevo", pie: "",
    porque: "Alumbra con el farol la cara del recién llegado." },
  { id: "conocido", momento: "Disco ya catalogado conectado", lam: "L05", estado: "Disco conocido",
    pie: "RODAJE-CORINTO conectado (última vez hace 12 días)", porque: "Su perro vuelve." },
  { id: "estructura", momento: "Escaneo: estructura de carpetas", lam: "L06", estado: "Escaneando",
    pie: "RODAJE-CORINTO · estructura de carpetas", porque: "Recorre el pórtico contando columnas." },
  { id: "miniaturas", momento: "Escaneo: miniaturas y datos técnicos", lam: "L07", estado: "Miniaturas",
    pie: "RODAJE-CORINTO · miniaturas", progreso: true, porque: "Ordena las tablillas una a una." },
  { id: "transcribir", momento: "Transcripción con Whisper", lam: "L08", estado: "Transcribiendo",
    pie: "RODAJE-CORINTO · transcribiendo audio", progreso: true, porque: "Escucha la lección (y la interrumpe)." },
  { id: "huellas", momento: "Huellas visuales (CLIP)", lam: "L09", estado: "Huellas visuales",
    pie: "RODAJE-ATENAS · huellas visuales", progreso: true, porque: "Aprende del muchacho que bebe con las manos." },
  { id: "vacio", momento: "Búsqueda sin resultados", lam: "L10", estado: "Sin resultados", pie: "",
    porque: "Pide limosna a una estatua: se acostumbra al no." },
  { id: "fallo", momento: "Fallo de un trabajo", lam: "L11", estado: "Fallo", pie: "",
    porque: "«Apártate, que me tapas el sol.»" },
  { id: "esperando", momento: "Esperando a que vuelva un disco", lam: "L12", estado: "Esperando un disco",
    pie: "Esperando a que vuelva RODAJE-ATENAS", porque: "Espera sentado en el camino." },
  { id: "equipaje", momento: "Descarga de componentes, copia del catálogo, copia de un disco incompleta", lam: "L13",
    estado: "Preparando el equipaje", pie: "descargando modelo de Whisper large-v3", progreso: true,
    porque: "Guarda sus pocas cosas en la alforja." },
  { id: "jornadas", momento: "Pestaña de jornadas", lam: "L14", estado: "Jornadas", pie: "Los días de rodaje",
    porque: "El reloj de sol marca la hora real del equipo." },
  { id: "comparar", momento: "Copia de un disco: comparar con su disco de copia", lam: "L15", estado: "Comparando con la copia",
    pie: "RODAJE-CORINTO · comparando", porque: "«No distingo los huesos de tu padre de los de un esclavo»: compara hasta no ver diferencia." },
  { id: "completar", momento: "Copia de un disco: completar lo que falta", lam: "L16", estado: "Completando la copia",
    pie: "RODAJE-CORINTO · copiando lo que falta", progreso: true, porque: "Enciende otro farol con el suyo: la luz se da sin perderse." },
  { id: "verificar", momento: "Copia de un disco: verificar a fondo", lam: "L17", estado: "Verificando la copia",
    pie: "RODAJE-CORINTO · verificando", progreso: true, porque: "Hijo de cambista: prueba una a una lo que vale cada moneda." },
];
