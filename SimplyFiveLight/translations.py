# Russian UI translations for simplyFive. Other languages are data files in
# locale/<Blender locale code>.json ({English: translation}).

import json
import os

LOCALE_DIR = os.path.join(os.path.dirname(__file__), "locale")
CONTEXT = "SimplyFiveLight"

# Must stay empty for a release: every supported locale includes every key.
TRIAL_KEYS = set()

TRANSLATIONS_RU = {
    "Crown cage for foliage normals": "Оболочка кроны для нормалей листвы",
    "Levels of detail": "Уровни детализации",
    "Look at this level from its distance, through a lens matching the Camera FOV in Preferences": "Посмотреть на уровень с заданного для него расстояния, с углом обзора Camera FOV из Preferences",
    "Preserve + Vegetation Cage": "Сохранить + оболочка растительности",
    "Preserve, then the foliage takes its normals from the crown cage (Vegetation tab). The trunk keeps its own": "Сохранить нормали, затем перенести на листву нормали оболочки кроны с вкладки Vegetation. Нормали ствола сохраняются",
    "Rebuild the surface on a voxel grid, then simplify it": "Перестроить поверхность на воксельной сетке, затем упростить",
    "Vegetation": "Растительность",
    "View from LOD Distance": "Вид с расстояния LOD",
    "Which unit this level's size is asked for in": "В каких единицах задаётся размер этого уровня",
    "Keep a percentage of the source triangle count": "Оставить долю от числа треугольников источника",
    "Reduce to an absolute triangle count. Platform budgets are written this way, and unlike a percentage it does not compound along a chained LOD": "Упростить до заданного числа треугольников. Бюджеты платформ записаны именно так, и, в отличие от процента, это число не накапливается вдоль цепочки LOD",
    "Triangles": "Треугольники",
    "Triangle count to reduce this LOD to. Counted on the finished object, after welding and any Decimate finish": "До скольких треугольников упростить этот LOD. Считается по готовому объекту, после сварки и добивки через Decimate",
    "Coincident duplicate faces cannot collapse.": "Совпадающие дубли граней не схлопываются.",
    "Turn on Drop Duplicated Faces in Preferences.": "Включите Drop Duplicated Faces в настройках.",
    "A UV map that was never unwrapped locks the mesh.": "Неразвёрнутая UV-карта блокирует меш.",
    "Turn on Ignore Unwrapped UV Maps in Preferences.": "Включите Ignore Unwrapped UV Maps в настройках.",
    "Part of the mesh did not simplify at all.": "Часть меша не упростилась совсем.",
    "Turn off Lock Open Edges.": "Снимите Lock Open Edges.",
    "LOD not built": "LOD не построен",
    "Generation stopped part way - see System Console. Ctrl+Z undoes what it did.": "Генерация остановилась на полпути - подробности в системной консоли. Ctrl+Z отменит сделанное.",
    "This level was not built.": "Этот уровень не построен.",
    "Details are in the System Console.": "Подробности - в системной консоли.",
    "Parts that never simplified fill much of this LOD.": "Значительную часть LOD занимает геометрия, которая не упростилась.",
    "Every switch is already set: this is as far as it collapses.": "Все переключатели уже включены: дальше эта геометрия не схлопывается.",
    "A whole part is missing from this LOD.": "Из LOD пропала целая часть.",
    "This LOD has more triangles than the previous LOD. Review the LOD chain.": "В этом LOD больше треугольников, чем в предыдущем. Проверьте цепочку LOD.",
    "Vertex groups were not transferred to this level.": "Вертексные группы на этот уровень не перенеслись.",
    "The transfer failed - see System Console.": "Перенос не удался - смотрите System Console.",
    "Finish with Decimate failed - see System Console.": "Finish with Decimate не сработал - смотрите System Console.",
    "Normals were not recalculated - see System Console.": "Нормали не пересчитаны - смотрите System Console.",
    "The importance mask was not applied: its vertex group is missing or empty.": "Маска важности не сработала: её вертексной группы нет или она пустая.",
    "Source normals could not be written: this LOD is fully smooth.": "Нормали исходника не записались: LOD полностью гладкий.",
    "To shade it, pick Normals: Recalculate + Sharp Loops.": "Чтобы вернуть острые рёбра, выберите Нормали: Пересчитать + Умные лупы.",
    "Show why this level came out the way it did. Collapsed, the count line stays": "Показывать, почему уровень получился таким. В свёрнутом виде остаётся строка со счётом",
    "A second UV map was dropped.": "Вторая UV-карта потеряна.",
    "The silhouette collapsed: this level lost part of the model's volume.": "Силуэт схлопнулся: уровень потерял часть объёма модели.",
    "The silhouette collapsed: this level is visibly smaller than the source.": "Силуэт схлопнулся: уровень заметно меньше исходника.",
    "Ask for more triangles at this level.": "Задайте на этом уровне больше треугольников.",
    "Turn on Multiple UV Channels to keep it.": "Включите Multiple UV Channels, чтобы её сохранить.",
    "Turn off Multiple UV Channels to keep only the active map.": "Выключите Multiple UV Channels, чтобы оставить только активную карту.",
    "Stopped at the error limit, not on geometry.": "Остановился на пределе ошибки, а не на геометрии.",
    "Stopped on geometry: vertices are locked where seams meet.": "Остановился на геометрии: вершины заблокированы на стыках швов.",
    "Prune removed whole disconnected parts.": "Prune удалил отдельные части целиком.",
    "Simplification went below the target.": "Упрощение ушло ниже цели.",
    "Source Mesh": "Исходник",
    "Switch by Viewport Distance": "Переключать по расстоянию до камеры",
    "The viewport camera picks the LOD shown: each level from its distance on, measured to lod_0's centre": "LOD выбирает камера вьюпорта: каждый уровень виден со своего расстояния, оно меряется до центра lod_0",
    "From this distance to the viewport camera on, this LOD is shown": "С этого расстояния до камеры вьюпорта показывается этот LOD",
    "Distance Scale": "Масштаб расстояний",
    "Multiplies every LOD distance: above 1 the LODs switch further away": "Умножает все расстояния LOD: больше 1 - LOD переключаются дальше",
    "Strong reduction": "Сильное упрощение",
    "Below 50%, Lock Open Edges can spend much of the triangle budget on open borders, leaving less for the rest of the shape.": "При цели ниже 50% Lock Open Edges может тратить значительную часть бюджета треугольников на открытые границы в ущерб остальной форме.",
    "Turn off Lock Open Edges, or switch to Standard.": "Отключите Lock Open Edges или выберите режим Standard.",
    "Pre-prune": "Предобрезка",
    "meshopt_simplifyPrune as a pre-pass: drops disconnected components smaller than this fraction of the mesh, before the main simplification. 0 = off. Independent of Target Error, unlike the Prune checkbox": "meshopt_simplifyPrune отдельным предпроходом: удаляет отсоединённые компоненты меньше этой доли меша, до основного упрощения. 0 = выключено. Порог не зависит от Target Error, в отличие от галочки Prune",
    "Regularize": "Регуляризация",
    "meshopt_SimplifyRegularize: more uniform triangles, at some cost to appearance and triangle count": "meshopt_SimplifyRegularize: более равномерные треугольники ценой внешнего вида и числа треугольников",
    "Off": "Выключена",
    "No regularization": "Без регуляризации",
    "Regularize Light": "Лёгкая регуляризация",
    "meshopt_SimplifyRegularizeLight: milder uniformity bias": "meshopt_SimplifyRegularizeLight: более мягкое выравнивание",
    "meshopt_SimplifyRegularize: full uniformity bias": "meshopt_SimplifyRegularize: полное выравнивание",
    "Restore Defaults": "Сбросить по умолчанию",
    "Importance Mask": "Маска важности",
    "Mask Source": "Источник маски",
    "Where the importance mask is read from": "Откуда читается маска важности",
    "Vertex Color": "Цвет вершин",
    "Vertex Group": "Вертекс-группа",
    "Importance Strength": "Сила важности",
    "Hard-Lock Above Threshold": "Жёсткая блокировка выше порога",
    "Details": "Детали",
    "Error Absolute (for multiple materials)": "Абсолютная ошибка (для нескольких материалов)",
    "LOD Preview (distance)": "Просмотр LOD (дистанция)",
    "Lock Open Edges": "Блокировать открытые рёбра",
    "Merge Threshold": "Порог слияния",
    "Merge by Distance": "Слияние по расстоянию",
    "Multiple UV Channels": "Несколько UV-каналов",
    "Carry every UV map onto the LODs, with names and active/render flags. Seams of every map constrain simplification; a map that blocks it is named in the panel. Off: only the active map. Applies to the whole queue": "Переносит на LOD все UV-карты, с именами и флагами active/render. Швы каждой карты ограничивают упрощение; карта, которая его блокирует, названа в панели. Выкл: только активная карта. Действует на всю очередь",
    "Mode": "Режим",
    "Naming": "Именование",
    "MSFS: use _LOD0 for Cube_LOD00, Cube_LOD01, ...": "MSFS: суффикс _LOD0 даёт Cube_LOD00, Cube_LOD01, ...",
    "Collection per LOD Level": "Коллекция на каждый уровень LOD",
    "Each LOD level goes into its own collection, <top object><suffix><N>, for exporters that read LODs by collection (MSFS: Collections mode)": "Каждый уровень LOD кладётся в свою коллекцию, <верхний объект><суффикс><N>, для экспортёров, которые берут LOD по коллекциям (MSFS: режим Collections)",
    "LOD Name Suffix": "Суффикс имён LOD",
    "Text between the base name and the LOD index ('_lod_' gives 'Cube_lod_1'). Existing LODs are not renamed and stop being recognized as a family": "Текст между базовым именем и номером LOD ('_lod_' даёт 'Cube_lod_1'). Существующие LOD не переименовываются и перестают распознаваться как семейство",
    "Normals": "Нормали",
    "Normals of the finished LOD. Source normals stop matching the geometry at low polycounts": "Нормали готового LOD. Нормали исходника перестают соответствовать геометрии на низком поликаунте",
    "Preserve (from source)": "Сохранить (из исходника)",
    "Carry the source mesh's normals onto the LOD. Best while simplification is moderate": "Перенести нормали исходного меша на LOD. Лучший вариант при умеренном упрощении",
    "Turn on Merge by Distance in Preferences": "Включите слияние по расстоянию в настройках",
    "Smooth Angle": "Угол сглаживания",
    "An edge above this angle is marked sharp on its own": "Ребро круче этого угла становится хардом само по себе",
    "Recalculate + Sharp Loops": "Пересчитать + Умные лупы",
    "Like Auto Smooth, but closes broken feature loops: a second, lower angle continues a line that has already started, short gaps are bridged, and stray fragments are dropped. For decimated meshes where a single threshold leaves loops open": "Как Auto Smooth, но достраивает разорванные лупы: второй, более низкий угол продолжает уже начатую линию, короткие разрывы достраиваются, обрывки убираются. Для упрощённых мешей, где одного порога не хватает и луп остаётся разорванным",
    "Recalculate + Smooth (experimental)": "Пересчитать + Сгладить (эксперимент)",
    "meshoptimizer generates the normals and then relaxes them, keeping edges above the angle hard. Evens out the blotchy shading an irregular triangulation leaves. Writes custom split normals, so it replaces edge marking instead of adding to it": "meshoptimizer сам считает нормали и затем расслабляет их, оставляя рёбра круче угла хардовыми. Выравнивает пятнистое затенение от неровной триангуляции. Пишет кастомные нормали, поэтому заменяет разметку рёбер, а не дополняет её",
    "Crease": "Складка",
    "Smoothing": "Сглаживание",
    "How hard the normals are relaxed afterwards, never across a hard edge. 0 = plain normals, 5 = very soft. Costs one pass per unit": "Насколько сильно сглаживаются нормали, никогда через хард. 0 = обычные нормали, 5 = очень мягко. Каждая единица - один проход",
    "Return to Edit Mode": "Возвращаться в режим правки",
    "Generating leaves Edit Mode, since regeneration replaces the object. With this on, Edit Mode is re-entered on it afterwards": "Генерация выходит из режима правки, потому что перегенерация заменяет объект. С этой опцией режим правки включается на нём обратно",
    "Crown & Branches": "Крона и ветки",
    "Check Silhouette": "Проверять силуэт",
    "Compare each level's volume and size with the source and warn in the panel when the shape collapsed. A message only, the LOD is not changed. Off skips the measurement": "Сравнивать объём и габарит каждого уровня с исходником и предупреждать в панели, если силуэт схлопнулся. Только сообщение, LOD не меняется. Выключено - не меряет",
    "Enable manual or automatic expansion of foliage cards and cut branches thinner than the chosen threshold. At zero, branches are kept. Disables Lock Open Edges": "Включает ручное или автоматическое расширение плашек листвы и срез веток тоньше заданного порога. При нулевом пороге ветки сохраняются. Отключает Lock Open Edges",
    "Flatten Panels": "Выравнивать панели",
    "Take the normals of flat panels from their own plane. Fixes flat geometry that shades as curved after the chamfer around it collapsed": "Берёт нормали плоских панелей с их собственной плоскости. Лечит плоскую геометрию, которая затеняется как изогнутая после схлопывания фаски по краю",
    "Fix Sliver Triangles": "Чинить сливеры",
    "Rotate the long edge of every needle-thin triangle onto its neighbour when that widens the pair. No vertex moves, creases and seams are not crossed. Scans are full of them": "Разворачивает длинную сторону каждого игольчатого треугольника на соседа, если пара от этого становится шире. Вершины не двигаются, складки и швы не пересекаются. Сканы полны такими",
    "Merge Narrow Islands": "Сливать узкие острова",
    "An island narrower than 4 texels at Texture Size joins its neighbour, and the hard edges between them are dropped. Fewer islands, fewer hard edges on thin strips": "Остров уже 4 текселей при выбранном размере текстуры вливается в соседа, харды между ними снимаются. Меньше островов и меньше хардов на тонких полосках",
    "Texture Size": "Размер текстуры",
    "Texture resolution this level is meant for": "Разрешение текстуры, на которое рассчитан этот уровень",
    "Bevel Ratio": "Порог фаски",
    "Largest border face, as a share of the panel's area, still counted as a chamfer. Higher catches wider chamfers, lower protects rounded shapes. 0 = off": "Наибольшая грань по краю, в долях площади панели, ещё считающаяся фаской. Больше — ловит широкие фаски, меньше — бережёт круглые формы. 0 = выключено",
    "Finish with Decimate": "Доводка через Decimate",
    "Protect UV Seams: on (Decimate finish)": "Protect UV Seams: включён (доводка Decimate)",
    "Build from Previous LOD": "Строить из предыдущего LOD",
    "Simplify from the previous LOD instead of lod 0 (chained LODs): gentler steps, accumulating error. The percentage still means % of lod 0. Falls back to lod 0 if the previous LOD is missing": "Упрощать из предыдущего LOD, а не из lod 0 (цепочка LOD): шаги мягче, ошибка накапливается. Процент по-прежнему означает % от lod 0. Если предыдущего LOD нет — берётся lod 0",
    "Normal Weight": "Вес нормалей",
    "Number of LODs": "Количество LOD",
    "Permissive (aggressive)": "Разрешающий (агрессивно)",
    "Preserve UVs & Normals": "Сохранять UV и нормали",
    "Protect UV Seams": "Защищать UV-швы",
    "Prune (aggressive)": "Обрезка (агрессивно)",
    "Target Error": "Целевая ошибка",
    "UV Weight": "Вес UV",
    "Vertex Update (moves UVs, more aggressive)": "Обновление вершин (сдвигает UV, агрессивнее)",
    "meshopt_simplifyWithAttributes: UV seams and hard edges enter the error metric as attribute discontinuities instead of being locked": "meshopt_simplifyWithAttributes: UV-швы и жёсткие рёбра входят в метрику ошибки как разрывы атрибутов, а не блокируются",
    "How many LOD objects to generate": "Сколько объектов LOD создать",
    "Keep small: a large value welds intentionally separate geometry across thin gaps": "Держите небольшим: большое значение сваривает специально разделённую геометрию через тонкие щели",
    "Max deviation, relative to mesh extents. Simplification stops early if it would exceed this before reaching the target percentage": "Максимальное отклонение относительно размеров меша. Упрощение останавливается раньше, если превысит его до достижения целевого процента",
    "meshopt_SimplifyVertex_Protect: locks vertices whose UV differs across a shared position, so Permissive collapses everywhere except UV seams. Only used together with Permissive": "meshopt_SimplifyVertex_Protect: блокирует вершины, чьи UV различаются в общей позиции — Permissive схлопывает везде, кроме UV-швов. Работает только вместе с Permissive",
    "Percentage of the original triangle count to keep for this LOD": "Процент треугольников от оригинала, который нужно сохранить для этого LOD",
    "Prevent open/boundary edges from moving during simplification": "Не позволяет открытым/граничным рёбрам двигаться во время упрощения",
    "Per-LOD parameters: error, option flags, attribute weights, importance mask": "Параметры уровня: ошибка, флаги опций, веса атрибутов, маска важности",
    "Weld coincident vertices on the result (Blender's Merge by Distance). UVs and normals are stored per face-corner, so welding does not blend them": "Сваривает совпадающие вершины результата (штатный Merge by Distance). UV и нормали хранятся по углу грани, поэтому сварка их не смешивает",
    "meshopt_SimplifyErrorAbsolute: Target Error becomes an absolute distance instead of relative to mesh extents": "meshopt_SimplifyErrorAbsolute: Target Error становится абсолютным расстоянием вместо относительного к размерам меша",
    "meshopt_SimplifyPermissive: allows collapsing across UV/normal seams while the error stays acceptable. Lower triangle count for some UV distortion": "meshopt_SimplifyPermissive: разрешает схлопывание через швы UV и нормалей, пока ошибка приемлема. Меньше треугольников ценой искажения UV",
    "meshopt_SimplifyPrune: lets the simplifier discard cheap disconnected components instead of only collapsing edges. Helps when the LOD stops well above its target": "meshopt_SimplifyPrune: позволяет отбрасывать дешёвые отсоединённые компоненты, а не только схлопывать рёбра. Помогает, когда LOD останавливается заметно выше цели",
    "meshopt_simplifyWithUpdate: moves vertex positions and UVs to fit the new topology instead of only picking among original vertices. Less distortion at aggressive ratios, at the cost of some UV drift": "meshopt_simplifyWithUpdate: сдвигает позиции вершин и UV под новую топологию, а не только выбирает среди исходных вершин. Меньше искажений на агрессивных процентах ценой сдвига UV",
    "Uses meshoptimizer by Arseny Kapoulkine (MIT License).": "Использует meshoptimizer, автор Arseny Kapoulkine (лицензия MIT).",
    "User Manual": "Руководство пользователя",
    "Website": "Сайт",
    "Telegram": "Телеграм",
    "Generate LODs": "Сгенерировать LOD",
    "Generating LODs": "Генерация LOD",
    "Generate This LOD": "Сгенерировать этот LOD",
    "Remove LOD from Chain": "Убрать LOD из цепочки",
    "Remove LOD %d from Chain": "Убрать LOD %d из цепочки",
    "Remove this level from the settings and shift later levels up. Existing objects stay in the scene": "Удаляет уровень из настроек и сдвигает следующие на одну позицию вверх. Готовые объекты остаются в сцене",
    "Only This LOD": "Только этот LOD",
    "Line Up LODs": "Выстроить LOD в ряд",
    "Lay every LOD of this family out in a row, isolated in local view. Press again, move the preview slider or use 'Only This LOD' to restore": "Выстраивает все LOD семейства в ряд, изолируя их в local view. Повторное нажатие, слайдер просмотра или 'Only This LOD' возвращают всё на место",
    "Nothing to line up - generate some LODs first.": "Нечего выстраивать — сначала сгенерируйте LOD.",
    "Switches every enabled task in the queue at once: 0 = lod_0 (closest), higher = further LODs. Each family is clamped to its own last level, so a part with fewer LODs shows its furthest one instead of disappearing": "Переключает сразу все включённые задачи очереди: 0 = lod_0 (ближайший), больше = дальние LOD. Каждое семейство ограничено своим последним уровнем, так что деталь с меньшим числом LOD показывает свой самый дальний, а не исчезает",
    "Show All LODs": "Показать все LOD",
    "Create every configured LOD, from lod_0": "Создать все настроенные LOD, из lod_0",
    "Hide every other LOD in this family. Use 'Show All LODs' to undo": "Скрыть все остальные LOD в этом семействе. Отменить — кнопкой 'Show All LODs'",
    "Regenerate just this LOD from lod_0, replacing it (others untouched)": "Перегенерировать только этот LOD из lod_0, заменяя его (остальные не трогаются)",
    "Unhide every LOD in this object's family": "Показать все LOD в семействе этого объекта",
    "Careful": "Осторожный",
    "Most precise: locks open edges, low Target Error, no attribute-crossing": "Самый точный: блокирует открытые рёбра, низкий Target Error, без пересечения атрибутов",
    "Standard": "Стандартный",
    "Balanced: keeps UVs/normals, Vertex Update on, moderate Target Error": "Сбалансированный: сохраняет UV/нормали, Vertex Update включён, умеренный Target Error",
    "Aggressive": "Агрессивный",
    "Permissive + Prune + protected UV seams, higher Target Error": "Permissive + Prune + защищённые UV-швы, более высокий Target Error",
    "Very Aggressive": "Очень агрессивный",
    "Like Aggressive with very low attribute weights and a higher Target Error. meshopt only - may stop above the requested percentage": "Как Aggressive с очень низкими весами атрибутов и более высоким Target Error. Только meshopt — может остановиться выше заданного процента",
    "Very Aggressive Alternative": "Очень агрессивный (альтернативный)",
    "Very Aggressive plus a Decimate pass down to the exact percentage, with UV seams protected. Which of the two works better depends on the model": "Very Aggressive плюс доводка через Decimate точно до процента, с защитой UV-швов. Какой из двух лучше — зависит от модели",
    "Clear Simplify": "Чистое упрощение",
    "Geometry only - no UVs, materials or colors carried - at a high Target Error, with normals rebuilt from the result. For very far/simple LODs": "Только геометрия — UV, материалы и цвета не переносятся — при высоком Target Error, с пересчётом нормалей по результату. Для очень дальних/простых LOD",
    "Simulates distance: 0 = lod_0 (closest), higher = further LODs. Same effect as the 'Only This LOD' buttons": "Имитирует дистанцию: 0 = lod_0 (ближайший), больше = дальние LOD. То же, что кнопки 'Only This LOD'",
    "Applies a set of options to this LOD. Changing any of them by hand switches this to Custom": "Применяет набор опций к этому LOD. Ручное изменение любой из них переключает режим на Custom",
    "Weight of surface normals in the error metric. 0 = shading may distort freely. meshoptimizer suggests around 1.0": "Вес нормалей поверхности в метрике ошибки. 0 = затенение может искажаться свободно. meshoptimizer советует около 1.0",
    "Weight of UV coordinates in the error metric. 0 = texture may stretch freely. UVs are 0-1 while positions are in scene units, so large meshes need values above 1 (meshoptimizer suggests 10-100)": "Вес UV-координат в метрике ошибки. 0 = текстура может растягиваться свободно. UV лежат в 0-1, а позиции — в единицах сцены, поэтому крупным моделям нужны значения выше 1 (meshoptimizer советует 10-100)",
    "Per-vertex importance map (1 = important, 0 = not): important areas cost more to collapse. Read from a color attribute or a vertex group. Needs 'Preserve UVs & Normals'": "Карта важности по вершинам (1 = важно, 0 = нет): важные области дороже схлопывать. Читается из слоя цвета или вертекс-группы. Нужна включённая 'Сохранять UV и нормали'",
    "Vertex group on the source object used as the importance mask": "Вертекс-группа исходного объекта, используемая как маска важности",
    "Also lock every vertex above the threshold outright, so it is never collapsed": "Дополнительно жёстко блокирует вершины выше порога — они никогда не схлопываются",
    "Reach the target percentage with Blender's Decimate (Collapse) when meshoptimizer stops short. Distorts UVs less than Permissive/Sloppy. Turns on Protect UV Seams and uses the importance mask": "Доводит до заданного процента штатным Decimate (Collapse), если meshoptimizer остановился раньше. Искажает UV меньше, чем Permissive/Sloppy. Включает Protect UV Seams и использует маску важности",
    "Luminance of the active color attribute: white = important, black = unimportant. Painted in Vertex Paint mode": "Яркость активного слоя цвета: белый = важно, чёрный = неважно. Красится в режиме Vertex Paint",
    "Weights of a named vertex group: 1 = important, 0 = unimportant. Painted in Weight Paint mode or assigned from a selection": "Веса указанной вертекс-группы: 1 = важно, 0 = неважно. Красится в режиме Weight Paint или назначается по выделению",
    "Share of the painted vertices that get meshopt_SimplifyVertex_Priority, brightest first, which makes them expensive to collapse. 0.1 anchors a tenth of the mask, 1.0 all of it. A weight, not a guarantee - use Hard-Lock for that": "Доля закрашенных вершин, получающих meshopt_SimplifyVertex_Priority — он делает их дорогими для схлопывания. Отбор идёт от самых ярких: 0.1 закрепляет десятую часть маски, 1.0 — всю. Это вес, а не гарантия — для гарантии есть Жёсткая блокировка",
    "Protect Material Borders": "Защищать границы материалов",
    "Same meshopt_SimplifyVertex_Protect flag, on vertices whose material differs across a shared position. Far fewer vertices than UV seams, so it costs much less. Only used together with Permissive - without it material borders are already kept": "Тот же флаг meshopt_SimplifyVertex_Protect, но на вершинах, у которых в общей позиции различается материал. Их на порядок меньше, чем UV-швов, поэтому и стоит намного дешевле. Работает только вместе с Permissive — без него границы материалов и так сохраняются",
    "Limit Prune": "Ограничивать обрезку",
    "Stop the prunes from deleting whole parts. Pre-prune is capped at a small share of the triangles, and if Prune still drops the result far below the requested percentage, Target Error is lowered and simplification re-run. Turn off when Prune is meant to strip parts on a distant LOD": "Не даёт обрезке удалять детали целиком. Предобрезке ставится потолок в небольшую долю треугольников, а если Prune всё равно уронил результат намного ниже запрошенного процента, Target Error снижается и упрощение повторяется. Выключайте, когда Prune должен срезать детали намеренно — на дальнем LOD",
    "Drop Duplicated Faces": "Убирать совпадающие грани",
    "Before simplifying, keep one triangle per set of three positions. Coincident copies (a surface duplicated for a second material) lock each other in meshoptimizer and never collapse. After simplifying, drop a triangle laid onto another of the same material. Buffers only - the source mesh is not touched": "Перед упрощением оставляет по одному треугольнику на каждый набор из трёх позиций. Совпадающие копии (поверхность, продублированная под второй материал) блокируют друг друга в meshoptimizer и не схлопываются. После упрощения убирает треугольник, легший на другой того же материала. Работает только с буферами — исходный меш не трогается",
    "Fill Holes": "Заделывать дырки",
    "Before simplifying, close every hole smaller than Hole Size: the cracks and pinholes a scan carries, which lock the simplifier and leave hard edges and seams ending on them. Buffers only - the source mesh is not touched": "Перед упрощением закрывает все дырки меньше Hole Size: трещины и дырочки скана, которые блокируют упрощение и оставляют на себе концы хардов и швов. Работает только с буферами — исходный меш не трогается",
    "Hole Size": "Размер дырки",
    "Largest hole still filled: its width as a share of the object's size. Real openings must stay above it": "Самая большая дырка, которая ещё заделывается: её ширина в долях размера объекта. Настоящие проёмы должны быть больше",
    "Fill Holes Opened by Simplification": "Заделывать дырки, открытые упрощением",
    "A border loop on the LOD with no hole of the source under it was opened by the collapse (a pruned patch, a sliver gone degenerate) and is closed. Real openings stay. Buffers only - the source mesh is not touched": "Контур границы на LOD, под которым на источнике дырки не было, открыт схлопыванием (срезанная заплатка, выродившийся сливер) и закрывается. Настоящие проёмы остаются. Работает только с буферами — исходный меш не трогается",
    "Source Checks": "Проверки исходника",
    "Check Now": "Проверить",
    "Check Updates": "Проверять обновления",
    "Once a day, ask the product site whether a newer version exists. One small request on a background thread, nothing is downloaded or installed and no data about you is sent. Works the same offline": "Раз в сутки спрашивает у сайта, вышла ли более новая версия. Один небольшой запрос в фоне: ничего не скачивается и не устанавливается, никакие данные о вас не отправляются. Без интернета работает как обычно",
    "Ask the product site whether a newer version exists": "Спросить у сайта, вышла ли новая версия",
    "up to date": "актуальная версия",
    "no version published yet": "версия ещё не опубликована",
    "Download": "Скачать",
    "Generated objects are named <object><suffix><N>. The original becomes <object><suffix>0 on the first Generate.": "LOD-объекты называются <объект><суффикс><N>. Исходник при первой генерации получает имя <объект><суффикс>0.",
    "Check for Duplicated Surfaces": "Проверять совпадающие поверхности",
    "Scan the source for triangles sharing all three positions before simplifying. Slow on very dense meshes. Turn off if you know the geometry has none - the warning and the removal below go with it": "Перед упрощением ищет в исходнике треугольники, лежащие на одних и тех же трёх точках. Медленно на очень плотных мешах. Выключайте, если уверены, что таких поверхностей нет — вместе с проверкой отключаются предупреждение и удаление ниже",
    "Check UV Maps": "Проверять UV-карты",
    "Scan every UV map of the source for the never-unwrapped layout that blocks simplification. Slow on very dense meshes. Turn off if you know the maps are unwrapped - the warning and the option below go with it": "Проверяет каждую UV-карту исходника на раскладку без развёртки, которая полностью блокирует упрощение. Медленно на очень плотных мешах. Выключайте, если уверены, что развёртка есть — вместе с проверкой отключаются предупреждение и опция ниже",
    "Accurate Vertex Colors": "Точный перенос цвета вершин",
    "Blend vertex colors along the collapse instead of keeping the surviving vertex's color. 0 is off. Higher values also let the color steer which edges collapse. Switches Vertex Update and Regularize on": "Смешивает цвета вершин при схлопывании вместо того, чтобы оставлять цвет уцелевшей вершины. 0 — выключено. Большие значения также дают цвету влиять на выбор схлопываемых рёбер. Включает Обновление вершин и Регуляризацию",
    "Optimize for GPU": "Оптимизировать под видеокарту",
    "Reorder triangles and vertices the way a GPU reads them: fewer vertex shader runs and less overdraw in the engine. Applies to every mesh of the family, lod_0 included - that one is your own object, so generating modifies it. Geometry is identical: nothing moves, only the order changes, and it is invisible in Blender. Applies to the whole batch: queue tasks do not store their own copy": "Переупорядочивает треугольники и вершины так, как их читает видеокарта: меньше работы вершинного шейдера и меньше перерисовки пикселей в движке. Геометрия не меняется вообще — меняется только порядок, в Blender это невидно. Применяется ко всем мешам семьи, включая lod_0 — а это ваш собственный объект, то есть генерация его изменит. Действует на всю очередь: задачи не хранят свою копию",
    "Ignore Unwrapped UV Maps": "Игнорировать неразвёрнутые UV",
    "A UV map that was added but never unwrapped holds the unit square on every face, which locks almost every vertex and blocks simplification entirely. With this on such a map is left out of the simplification and the LOD gets it back unchanged": "UV-карта, которая создана, но не развёрнута, содержит на каждой грани полный квадрат 0-1. Из-за этого почти все вершины оказываются заблокированы и упрощение не работает вовсе. С включённой опцией такая карта не участвует в упрощении, а в LOD попадает без изменений",
    "UV map blocks simplification": "UV-карта блокирует упрощение",
    "Batch Queue": "Очередь задач",
    "Queue several objects and generate them in one run": "Поставить в очередь несколько объектов и обработать их за один запуск",
    "Add Selected to Queue": "Добавить выделенное в очередь",
    "Apply Settings to Selected": "Применить настройки к выделенным",
    "Clear Queue": "Очистить очередь",
    "Generate All Tasks": "Обработать все задачи",
    "Optimize": "Оптимизировать",
    "Put lod_0 into GPU vertex order now, without generating LODs. The button clears once the level is in order": "Переставить вершины lod_0 под видеокарту сейчас, без генерации LOD. Кнопка пропадёт, когда уровень будет готов",
    "Don't Touch Original": "Не трогать оригинал",
    "Scan": "Скан",
    "Photogrammetry: shape, UV layout and vertex colors come first, at the cost of normal accuracy. Also an aggressive pre-prune pass that clears scanning debris": "Фотограмметрия: приоритет сохранения формы, UV-развёртки и цвета вершин, ценой корректности нормалей. Также агрессивный проход пре-прун, убирающий мусор скана",
    "Generate from a copy. The original keeps its name, its mesh and its vertex order, and is hidden in the viewport and in renders": "Генерировать с копии. Оригинал сохраняет имя, свой меш и порядок вершин и прячется во вьюпорте и в рендере",
    "Simplify Parts Together": "Упрощать части вместе",
    "Simplify the hierarchy's meshes as one mesh: where parts meet vertex to vertex, both sides reduce alike, no gaps. The percentage counts the whole asset. LOD preview and the LOD buttons switch every part": "Упростить меши иерархии как один меш: где части стыкуются вершина к вершине, обе стороны упрощаются одинаково, без щелей. Процент считается от всего ассета. Предпросмотр LOD и кнопки LOD переключают все части",
    "Parts": "Части",
    "Which meshes go together": "Какие меши упрощаются вместе",
    "Whole Hierarchy": "Вся иерархия",
    "Every mesh under the topmost parent of the active object": "Все меши под самым верхним родителем активного объекта",
    "Active and Children": "Активный и дочерние",
    "The active mesh and the meshes below it": "Активный меш и меши под ним",
    "Repair Torn UV Islands": "Чинить разорванные UV-острова",
    "A collapse across an unprotected UV seam leaves a triangle with corners from two islands, and its texture smears across the atlas. Such a corner gets the UV of its triangle's island, read off the source. The triangle count does not change": "Схлопывание через незащищённый UV-шов оставляет треугольник с углами с двух островов, и текстура размазывается через атлас. Такой угол получает UV острова своего треугольника, считанный с исходника. Число треугольников не меняется",
    "Match UV Maps by Order": "Сопоставлять UV-карты по порядку",
    "Simplify Parts Together lines the parts' UV maps up by position, the way engines read them: a car from Blender and wheels from 3ds Max name the same channel differently. Off: by name": "Упрощение частей вместе сопоставляет UV-карты частей по порядку, как их читают движки: машина из Blender и колёса из 3ds Max называют один и тот же канал по-разному. Выключено: по имени",
    "Remove Materials": "Удалять материалы",
    "Pick materials to take out of the far LODs": "Выбрать материалы, которые убираются с дальних LOD",
    "Remove From": "Убрать с",
    "Keep": "Оставить",
    "Every level keeps this material": "Материал остаётся на всех уровнях",
    "From LOD 1": "С LOD 1",
    "Gone from LOD 1 on": "Убран начиная с LOD 1",
    "From LOD 2": "С LOD 2",
    "Gone from LOD 2 on": "Убран начиная с LOD 2",
    "From LOD 3": "С LOD 3",
    "Gone from LOD 3 on": "Убран начиная с LOD 3",
    "From LOD 4": "С LOD 4",
    "Gone from LOD 4 on": "Убран начиная с LOD 4",
    "From LOD 5": "С LOD 5",
    "Gone from LOD 5 on": "Убран начиная с LOD 5",
    "Simplify Parts Together: off (Finish with Decimate)": "Упрощать части вместе: выключено (Доводка через Decimate)",
    "Thin walls folded onto each other: dark faces, sharp edges.": "Тонкие стенки сложились друг на друга: тёмные грани, острые рёбра.",
    "Viewing distance in metres: the error stays within one pixel there. Screen height and camera FOV are in Preferences": "Расстояние обзора в метрах: ошибка там не больше одного пикселя. Высота экрана и FOV камеры задаются в настройках",
    "Distance": "Расстояние",
    "Viewing distance in metres this LOD is built for": "Расстояние обзора в метрах, для которого строится этот LOD",
    "Max Triangles": "Макс. треугольников",
    "Cap for the distance target: a level that keeps more is cut down to this count, past one pixel. 0 = no cap": "Потолок для цели по расстоянию: уровень, где осталось больше, урезается до этого числа, с ошибкой больше пикселя. 0 = без потолка",
    "Screen Height": "Высота экрана",
    "Vertical resolution the distance target is judged at": "Вертикальное разрешение, по которому считается цель по расстоянию",
    "Camera FOV": "FOV камеры",
    "Vertical field of view of the game camera, as Unity and UNIGINE set it. Unreal's 90 horizontal at 16:9 is about 59 vertical": "Вертикальный угол обзора игровой камеры, как его задают Unity и UNIGINE. 90 по горизонтали в Unreal при 16:9 - это примерно 59 по вертикали",
    "Distance Target": "Цель по расстоянию",
    "Tolerance {}, object {}": "Допуск {}, объект {}",
    "Tolerance {}": "Допуск {}",
    "Under a pixel at this distance.": "Меньше пикселя на этом расстоянии.",
    "The whole object is under a pixel at this distance.": "На этом расстоянии весь объект меньше пикселя.",
    "Lower the distance, or hide the object from here in the engine.": "Уменьшите расстояние или скройте объект с этого расстояния в движке.",
    "Close this notice. It comes back when what it reports changes": "Закрыть это сообщение. Оно появится снова, когда изменится то, о чём оно сообщает",
    "Behavior": "Поведение",
    "Result": "Результат",
    'Available in SimplyFive Pro': 'Доступно в SimplyFive Pro',
    'This is a SimplyFive Pro feature.': 'Эта функция доступна в SimplyFive Pro.',
    'Get SimplyFive Pro': 'Получить SimplyFive Pro',
    'Batch queue - available in Pro': 'Пакетная очередь — доступна в Pro',
    'Set Mode': 'Выбрать режим',
    'Put every setting in this panel back to the value it ships with. Only the settings - no object is touched, and Ctrl+Z brings the old ones back': 'Вернуть настройки панели к заводским значениям. Объекты не изменяются; Ctrl+Z возвращает прежние настройки',
    'Mode:': 'Режим:',
    'Normals:': 'Нормали:',
    'Select a mesh object.': 'Выберите меш-объект.',
    'Weight transfer is in SimplyFive Pro.': 'Перенос весов доступен в SimplyFive Pro.',
    'Shape key transfer is in SimplyFive Pro.': 'Перенос шейпкеев доступен в SimplyFive Pro.',
    'Try a more aggressive Mode.': 'Попробуйте более агрессивный Mode.',
    'Use a Mode without Pre-prune (Careful or Standard).': 'Выберите Mode без Pre-prune: Careful или Standard.',
    'Try Careful to keep small parts.': 'Попробуйте Careful, чтобы сохранить мелкие детали.',
    'Try Careful to keep the shape.': 'Попробуйте Careful, чтобы сохранить форму.',
    'Try a less aggressive Mode.': 'Попробуйте менее агрессивный Mode.',
    'Try Very Aggressive without Decimate.': 'Попробуйте Very Aggressive без Decimate.',
    'Active: {0}': 'Активный: {0}',
    'Generated {0} LOD(s): {1}': 'Создано LOD: {0}. {1}',
    'LOD {0} ({1}->{2} tris, err {3:.4f})': 'LOD {0} ({1}->{2} трис., погрешность {3:.4f})',
    '{0} ({1}->{2} tris, err {3:.4f})': '{0} ({1}->{2} трис., погрешность {3:.4f})',
    "LOD {0} doesn't exist yet - generate it first.": 'LOD {0} ещё не существует — сначала создайте его.',
    'LOD {0} failed - see System Console.': 'Не удалось создать LOD {0} — подробности в System Console.',
    'LOD {0} not generated - see System Console. Generated {1}: {2}': 'LOD {0} не созданы — подробности в System Console. Создано {1}: {2}',
    'LOD {0} not generated - see System Console. {1} parts together: {2}': 'LOD {0} не созданы — подробности в System Console. Частей вместе: {1}. {2}',
    'Stopped: LOD {0} not regenerated. Generated {1}: {2}': 'Остановлено: LOD {0} не пересозданы. Создано {1}: {2}',
    'Stopped: LOD {0} not regenerated. {1} parts together: {2}': 'Остановлено: LOD {0} не пересозданы. Частей вместе: {1}. {2}',
    'size -{0:.0f}%': 'размер −{0:.0f}%',
    'volume -{0:.0f}%': 'объём −{0:.0f}%',
    '{0} -> {1} tris': '{0} → {1} трис.',
    '{0} / {1} tris in {2} spots': '{0} / {1} трис. в {2} местах',
    '{0} from {1}': '{0} с расстояния {1}',
    '{0} is already in GPU order': '{0} уже упорядочен для GPU',
    '{0} of the LOD': '{0} от LOD',
    '{0} parts together: {1}': 'Частей вместе: {0}. {1}',
    '{0} reordered for GPU': '{0} упорядочен для GPU',
    '{0} tris': '{0} трис.',
    '{0} tris / {1} verts': '{0} трис. / {1} вершин',
    '{0} tris, {1:.0f}%': '{0} трис., {1:.0f}%',
    '{0}. UV map {1} is not unwrapped {2}.': '{0}. UV-карта {1} не развёрнута {2}.',
    '{0}. {1}: {2} - those faces cannot simplify.': '{0}. {1}: {2} — эти грани не упрощаются.',
    '{0}: GPU order failed - see System Console.': '{0}: не удалось упорядочить для GPU — подробности в System Console.',
    '{0}: UV map {1} is not unwrapped {2}. Generated {3}: {4}': '{0}: UV-карта {1} не развёрнута {2}. Создано {3}: {4}',
    '{0}: {1} - those faces cannot simplify. See System Console. Generated {2}: {3}': '{0}: {1} — эти грани не упрощаются. Подробности в System Console. Создано {2}: {3}',
    '{0}: {1} -> {2} tris, error {3:.4f}': '{0}: {1} → {2} трис., погрешность {3:.4f}',
    'and was ignored': 'и была пропущена',
    'and blocks simplification': 'и мешает упрощению',
    '{0} available!': 'Доступна версия {0}!',
}


def _load_locales():
    # A broken or unreadable file drops only its own language.
    tables = {}
    try:
        names = sorted(os.listdir(LOCALE_DIR))
    except OSError:
        return tables
    for name in names:
        code, ext = os.path.splitext(name)
        if ext != ".json":
            continue
        try:
            with open(os.path.join(LOCALE_DIR, name), encoding="utf-8") as f:
                table = json.load(f)
        except (OSError, ValueError) as exc:
            print(f"[LOD Generator] Language file {name} skipped: {exc}")
            continue
        if isinstance(table, dict):
            tables[code] = {k: v for k, v in table.items()
                            if isinstance(k, str) and isinstance(v, str)}
    return tables


def _build_translations_dict():
    # Operator button text is looked up in the "Operator" context, not "*".
    # Russian lives here and is never overridden by a file.
    result = {}
    for code, table in {**_load_locales(), "ru_RU": TRANSLATIONS_RU}.items():
        entries = result[code] = {}
        for source, translated in table.items():
            entries[("*", source)] = translated
            entries[("Operator", source)] = translated
            entries[(CONTEXT, source)] = translated
    # Disabled RNA controls keep their original translated help after the heading.
    for entries in result.values():
        heading = entries.get((CONTEXT, "Available in SimplyFive Pro"), "Available in SimplyFive Pro")
        for (context, source), translated in list(entries.items()):
            entries[(context, "Available in SimplyFive Pro\n\n" + source)] = heading + "\n\n" + translated
    return result


def pgettext_iface(text):
    import bpy
    return bpy.app.translations.pgettext_iface(text, CONTEXT)


def pgettext_tip(text):
    import bpy
    return bpy.app.translations.pgettext_tip(text, CONTEXT)


def prepare_class(cls):
    """Give our RNA labels/enums their own context before registration.

    Blender's built-in dictionary wins in '*' (e.g. Normal Weight becomes
    the unrelated Base Weight in Russian). Include inherited mode fields.
    """
    for base in cls.__mro__:
        # Blender's AddPresetBase is shared by other add-ons. Its deferred
        # properties keep Blender's own context; never mutate that mixin.
        if not (base.__module__ == __package__ or
                base.__module__.startswith(__package__ + '.')):
            continue
        for prop in base.__dict__.get('__annotations__', {}).values():
            keywords = getattr(prop, 'keywords', None)
            if keywords is not None:
                keywords.setdefault('translation_context', CONTEXT)
    if any(base.__name__ in {'Operator', 'Panel', 'Menu'} for base in cls.__mro__):
        cls.bl_translation_context = CONTEXT
