import re
from collections import defaultdict

import bpy
from bpy.app.handlers import persistent
from bpy.props import BoolProperty, EnumProperty, PointerProperty, StringProperty
from bpy.types import AddonPreferences, Menu, Operator, Panel, PropertyGroup


_NATURAL_SPLIT_RE = re.compile(r"(\d+)")

# Preferred display order when sorting by object type.
_OBJECT_TYPE_ORDER = {
    "MESH": 0,
    "CURVE": 1,
    "SURFACE": 2,
    "META": 3,
    "FONT": 4,
    "CURVES": 5,
    "POINTCLOUD": 6,
    "VOLUME": 7,
    "GREASEPENCIL": 8,
    "GPENCIL": 8,
    "ARMATURE": 9,
    "LATTICE": 10,
    "EMPTY": 11,
    "LIGHT": 12,
    "LIGHT_PROBE": 13,
    "CAMERA": 14,
    "SPEAKER": 15,
}

SORT_CRITERIA = (
    ("TYPE", "種類", "オブジェクト種類で並べ替え", "SORTBYEXT"),
    ("NAME", "名前", "名前（自然順）で並べ替え", "SORTALPHA"),
    ("VISIBILITY", "表示", "表示中のオブジェクトを上に並べ替え", "HIDE_OFF"),
    ("VERTICES", "頂点数", "メッシュの頂点数が多い順に並べ替え（メッシュ以外は常に末尾）", "SORTSIZE"),
)

SORT_CRITERIA_MAP = {ident: (label, desc, icon) for ident, label, desc, icon in SORT_CRITERIA}

SORT_MODE_ITEMS = [
    (ident, label, desc, icon, idx)
    for idx, (ident, label, desc, icon) in enumerate(SORT_CRITERIA)
]


def natural_key(text: str):
    """Natural sort key (e.g. Cube.2 comes before Cube.10)."""
    parts = _NATURAL_SPLIT_RE.split(text.casefold())
    return tuple(int(p) if p.isdigit() else p for p in parts)


# ---------------------------------------------------------------------------
# Sort keys
# ---------------------------------------------------------------------------

def _object_vertex_count(obj: bpy.types.Object):
    """Vertex count for mesh objects, None for everything else."""
    if obj.type == "MESH" and obj.data is not None:
        return len(obj.data.vertices)
    return None


def _object_is_hidden(obj: bpy.types.Object, view_layer) -> bool:
    if obj.hide_viewport:
        return True
    if view_layer is None:
        return False
    try:
        return bool(obj.hide_get(view_layer=view_layer))
    except (RuntimeError, TypeError):
        # Object not present in this view layer.
        return False


def _object_criterion_key(obj: bpy.types.Object, mode: str, view_layer):
    """Comparable key for one criterion, or None when the criterion does not apply.

    Items whose key is None always go after the others, whether the stage is
    ascending or descending (e.g. non-mesh objects when sorting by vertex count).
    """
    if mode == "TYPE":
        return (_OBJECT_TYPE_ORDER.get(obj.type, 99), obj.type)
    if mode == "VISIBILITY":
        return 1 if _object_is_hidden(obj, view_layer) else 0
    if mode == "VERTICES":
        count = _object_vertex_count(obj)
        return None if count is None else -count
    if mode == "NAME":
        return natural_key(obj.name)
    return None


def _collection_vertex_count(col: bpy.types.Collection) -> int:
    return sum(
        len(obj.data.vertices)
        for obj in col.all_objects
        if obj.type == "MESH" and obj.data is not None
    )


def _collection_criterion_key(col: bpy.types.Collection, mode: str, layer_map):
    """Same as _object_criterion_key, for child collections.

    TYPE has no meaning for collections: it returns None, so that stage
    leaves the order untouched.
    """
    if mode == "NAME":
        return natural_key(col.name)
    if mode == "VISIBILITY":
        lc = layer_map.get(col.as_pointer())
        hidden = col.hide_viewport or (lc is not None and (lc.exclude or lc.hide_viewport))
        return 1 if hidden else 0
    if mode == "VERTICES":
        return -_collection_vertex_count(col)
    return None


def _stable_sort(items, key_of, reverse: bool):
    """Stable sort; items whose key is None keep their order and go last."""
    keyed = []
    rest = []
    for item in items:
        key = key_of(item)
        if key is None:
            rest.append(item)
        else:
            keyed.append((key, item))
    keyed.sort(key=lambda pair: pair[0], reverse=reverse)
    return [item for _key, item in keyed] + rest


def multi_stage_sort(items, name_of, key_of, stages):
    """Sort items by stages [(mode, reverse), ...] listed parent first.

    Natural name order is the final tie-breaker. Python's sort is stable,
    so the child stage is applied before the parent stage.
    """
    result = sorted(items, key=lambda item: natural_key(name_of(item)))
    for mode, reverse in reversed(stages):
        result = _stable_sort(result, lambda item, m=mode: key_of(item, m), reverse)
    return result


# ---------------------------------------------------------------------------
# Applying the sort
# ---------------------------------------------------------------------------

def iter_scene_collections(root_collection: bpy.types.Collection):
    """Yield every unique collection reachable from root_collection."""
    visited = set()
    stack = [root_collection]
    while stack:
        col = stack.pop()
        ptr = col.as_pointer()
        if ptr in visited:
            continue
        visited.add(ptr)
        yield col
        stack.extend(col.children)


def _layer_collection_map(view_layer):
    result = {}
    if view_layer is None:
        return result
    stack = [view_layer.layer_collection]
    while stack:
        lc = stack.pop()
        result[lc.collection.as_pointer()] = lc
        stack.extend(lc.children)
    return result


def scene_view_layer(scene: bpy.types.Scene):
    """The view layer the user is looking at for this scene."""
    context = bpy.context
    if getattr(context, "scene", None) == scene and getattr(context, "view_layer", None):
        return context.view_layer
    wm = getattr(context, "window_manager", None)
    if wm is not None:
        for window in wm.windows:
            if window.scene == scene:
                return window.view_layer
    return scene.view_layers[0] if scene.view_layers else None


def _active_stages(settings):
    stages = []
    if settings.primary_mode in SORT_CRITERIA_MAP:
        stages.append((settings.primary_mode, settings.primary_reverse))
        if (
            settings.secondary_mode in SORT_CRITERIA_MAP
            and settings.secondary_mode != settings.primary_mode
        ):
            stages.append((settings.secondary_mode, settings.secondary_reverse))
    return stages


def _set_index(item, attr: str, value: int) -> int:
    """Write only when the value changes (avoids needless updates). Returns 1 if written."""
    if getattr(item, attr) != value:
        setattr(item, attr, value)
        return 1
    return 0


def apply_custom_sort(scene: bpy.types.Scene, view_layer=None) -> int:
    """Write sort_index / parented_sort_index on all editable collections in the scene.

    Returns the number of indices that actually changed.
    """
    settings = scene.outline_sorter
    stages = _active_stages(settings)
    if not stages:
        return 0
    if view_layer is None:
        view_layer = scene_view_layer(scene)
    layer_map = _layer_collection_map(view_layer) if settings.sort_collections else {}

    changed = 0
    for col in iter_scene_collections(scene.collection):
        # Skip non-overridden linked collections (read-only).
        if col.library is not None and col.override_library is None:
            continue

        # 1. Sort objects in this collection.
        pairs = list(zip(col.objects, col.collection_objects))
        if pairs:
            pairs_sorted = multi_stage_sort(
                pairs,
                name_of=lambda item: item[0].name,
                key_of=lambda item, mode: _object_criterion_key(item[0], mode, view_layer),
                stages=stages,
            )
            for idx, (_obj, col_obj) in enumerate(pairs_sorted):
                changed += _set_index(col_obj, "sort_index", idx)

            # Assign contiguous parented_sort_index per parent group.
            by_parent = defaultdict(list)
            for obj, col_obj in pairs_sorted:
                if obj.parent is not None:
                    by_parent[obj.parent.as_pointer()].append(col_obj)
            for sibling_list in by_parent.values():
                for idx, col_obj in enumerate(sibling_list):
                    changed += _set_index(col_obj, "parented_sort_index", idx)

        # 2. Sort child collections with the same criteria (optional).
        #    A criterion that does not apply to collections (TYPE) is skipped,
        #    leaving natural name order as the fallback.
        if settings.sort_collections:
            child_pairs = list(zip(col.children, col.collection_children))
            if child_pairs:
                child_sorted = multi_stage_sort(
                    child_pairs,
                    name_of=lambda item: item[0].name,
                    key_of=lambda item, mode: _collection_criterion_key(item[0], mode, layer_map),
                    stages=stages,
                )
                for idx, (_child, col_child) in enumerate(child_sorted):
                    changed += _set_index(col_child, "sort_index", idx)

    return changed


def _set_outliner_sort_method(context, method: str):
    space = context.space_data
    if space and space.type == "OUTLINER":
        space.sort_method = method
        if context.area:
            context.area.tag_redraw()
        return

    for window in context.window_manager.windows:
        for area in window.screen.areas:
            if area.type == "OUTLINER":
                for sp in area.spaces:
                    if sp.type == "OUTLINER":
                        sp.sort_method = method
                area.tag_redraw()


# ---------------------------------------------------------------------------
# Automatic re-sort
# ---------------------------------------------------------------------------

_AUTO_RESORT_DELAY = 0.3  # seconds; throttles re-sorting during rapid edits
_auto_resort_pending = False
_msgbus_owner = object()


def get_prefs():
    addon = bpy.context.preferences.addons.get(__package__)
    return addon.preferences if addon is not None else None


def _auto_resort_enabled() -> bool:
    prefs = get_prefs()
    return prefs is None or prefs.auto_resort


def _custom_sort_scenes():
    """(scene, view_layer, outliner areas) for every window whose Outliner uses custom sort."""
    found = {}
    wm = bpy.context.window_manager
    if wm is None:
        return []
    for window in wm.windows:
        scene = window.scene
        if not scene.outline_sorter.primary_mode:
            continue
        for area in window.screen.areas:
            if area.type != "OUTLINER":
                continue
            space = area.spaces.active
            if space.sort_method == "CUSTOM" and space.display_mode in {"VIEW_LAYER", "SCENES"}:
                key = (scene.as_pointer(), window.view_layer.as_pointer())
                found.setdefault(key, (scene, window.view_layer, []))[2].append(area)
    return list(found.values())


def auto_resort_tick():
    """Timer callback: re-apply the custom sort where something changed."""
    global _auto_resort_pending
    _auto_resort_pending = False
    if not _auto_resort_enabled():
        return None
    for scene, view_layer, areas in _custom_sort_scenes():
        if apply_custom_sort(scene, view_layer):
            for area in areas:
                area.tag_redraw()
    return None


def schedule_auto_resort(*_args):
    global _auto_resort_pending
    if _auto_resort_pending or not _auto_resort_enabled():
        return
    _auto_resort_pending = True
    bpy.app.timers.register(auto_resort_tick, first_interval=_AUTO_RESORT_DELAY)


@persistent
def _on_depsgraph_update(_scene, _depsgraph):
    # Our own index writes trigger this too, but the next tick finds nothing
    # left to change and stops, so there is no feedback loop.
    schedule_auto_resort()


def _subscribe_msgbus():
    bpy.msgbus.clear_by_owner(_msgbus_owner)
    # Renames and visibility toggles do not always reach the depsgraph handler.
    for key in (
        (bpy.types.Object, "name"),
        (bpy.types.Object, "hide_viewport"),
        (bpy.types.Collection, "name"),
        (bpy.types.Collection, "hide_viewport"),
        (bpy.types.LayerCollection, "exclude"),
        (bpy.types.LayerCollection, "hide_viewport"),
    ):
        bpy.msgbus.subscribe_rna(
            key=key,
            owner=_msgbus_owner,
            args=(),
            notify=schedule_auto_resort,
        )


@persistent
def _on_load_post(*_args):
    global _auto_resort_pending
    _auto_resort_pending = False
    # Message bus subscriptions are cleared when a file is loaded.
    _subscribe_msgbus()


# ---------------------------------------------------------------------------
# Settings / preferences
# ---------------------------------------------------------------------------

class OutlineSorterPreferences(AddonPreferences):
    bl_idname = __package__

    auto_resort: BoolProperty(
        name="自動で並べ替え直す",
        description=(
            "オブジェクトの追加・名前変更・表示切替などを検知して、"
            "現在のソート設定で自動的に並べ替え直します"
        ),
        default=True,
    )

    def draw(self, context):
        draw_preferences(self.layout, self, context)


def draw_preferences(layout, prefs, context):
    layout.prop(prefs, "auto_resort")

    layout.separator()
    layout.label(text="ショートカット（アウトライナー上で有効）")
    kc = context.window_manager.keyconfigs.user
    km, kmi = find_user_pie_keymap_item(kc)
    if kmi is None:
        layout.label(text="キーマップが見つかりません", icon="ERROR")
        return
    import rna_keymap_ui

    col = layout.column()
    col.context_pointer_set("keymap", km)
    rna_keymap_ui.draw_kmi([], kc, km, kmi, col, 0)


class OutlineSorterSettings(PropertyGroup):
    primary_mode: StringProperty(
        name="親ソート (1)",
        default="",
    )
    secondary_mode: StringProperty(
        name="子ソート (2)",
        default="",
    )
    primary_reverse: BoolProperty(
        name="親ソートを降順",
        description="親ソート（1）の並び順を反転します",
        default=False,
    )
    secondary_reverse: BoolProperty(
        name="子ソートを降順",
        description="子ソート（2）の並び順を反転します",
        default=False,
    )
    sort_collections: BoolProperty(
        name="コレクションも並べ替え",
        description=(
            "サブコレクション同士も同じ基準（名前・表示・頂点数）で並べ替えます。"
            "「種類」はコレクションには適用されず、名前順になります"
        ),
        default=True,
        update=lambda self, context: schedule_auto_resort(),
    )


# ---------------------------------------------------------------------------
# Operators
# ---------------------------------------------------------------------------

class OUTLINER_OT_outline_sorter_click(Operator):
    bl_idname = "outliner.outline_sorter_click"
    bl_label = "ソート基準を選択"
    bl_description = (
        "1回目に押した項目が「親ソート (1・青)」、2回目に押した項目が「子ソート (2・赤)」になります。"
        "選択中の項目をもう一度押すと解除します"
    )
    bl_options = {"REGISTER", "UNDO"}

    mode: EnumProperty(
        name="並べ替え基準",
        items=SORT_MODE_ITEMS,
        default="TYPE",
    )

    def execute(self, context):
        settings = context.scene.outline_sorter
        space = context.space_data
        if space and space.type == "OUTLINER":
            is_custom = space.sort_method == "CUSTOM"
        else:
            is_custom = bool(settings.primary_mode)

        # If Outliner was in ALPHA / NONE, start fresh with this button as parent sort.
        if not is_custom:
            settings.primary_mode = self.mode
            settings.secondary_mode = ""
        elif settings.primary_mode == self.mode:
            # Clicking parent removes it and promotes child (if any) to parent.
            settings.primary_mode = settings.secondary_mode
            settings.secondary_mode = ""
            if settings.primary_mode:
                settings.primary_reverse = settings.secondary_reverse
                settings.secondary_reverse = False
        elif settings.secondary_mode == self.mode:
            # Clicking child removes child only.
            settings.secondary_mode = ""
        elif not settings.primary_mode:
            settings.primary_mode = self.mode
        else:
            # Parent already exists -> assign/replace child sort.
            settings.secondary_mode = self.mode

        if not settings.primary_mode:
            _set_outliner_sort_method(context, "ALPHA")
            return {"FINISHED"}

        apply_custom_sort(context.scene, context.view_layer)
        _set_outliner_sort_method(context, "CUSTOM")
        return {"FINISHED"}


class OUTLINER_OT_outline_sorter_toggle_reverse(Operator):
    bl_idname = "outliner.outline_sorter_toggle_reverse"
    bl_label = "昇順 / 降順を切り替え"
    bl_description = "昇順・降順を切り替えて再ソートします"
    bl_options = {"REGISTER", "UNDO"}

    target: EnumProperty(
        name="対象",
        items=[
            ("PRIMARY", "親ソート (1)", "親ソートの昇順/降順を反転"),
            ("SECONDARY", "子ソート (2)", "子ソートの昇順/降順を反転"),
        ],
        default="PRIMARY",
    )

    def execute(self, context):
        settings = context.scene.outline_sorter
        if self.target == "SECONDARY":
            settings.secondary_reverse = not settings.secondary_reverse
        else:
            settings.primary_reverse = not settings.primary_reverse

        if settings.primary_mode:
            apply_custom_sort(context.scene, context.view_layer)
            _set_outliner_sort_method(context, "CUSTOM")
        return {"FINISHED"}


class OUTLINER_OT_outline_sorter_reapply(Operator):
    bl_idname = "outliner.outline_sorter_reapply"
    bl_label = "並べ替えを再適用"
    bl_description = "現在のソート設定のまま、もう一度並べ替えます（追加・変更したオブジェクトを反映）"
    bl_options = {"REGISTER", "UNDO"}

    @classmethod
    def poll(cls, context):
        scene = context.scene
        return scene is not None and bool(scene.outline_sorter.primary_mode)

    def execute(self, context):
        apply_custom_sort(context.scene, context.view_layer)
        _set_outliner_sort_method(context, "CUSTOM")
        return {"FINISHED"}


class OUTLINER_OT_outline_sorter_clear(Operator):
    bl_idname = "outliner.outline_sorter_clear"
    bl_label = "ソート選択をクリア"
    bl_description = "親・子ソートの選択をリセットして標準アルファベット順に戻します"
    bl_options = {"REGISTER", "UNDO"}

    def execute(self, context):
        settings = context.scene.outline_sorter
        settings.primary_mode = ""
        settings.secondary_mode = ""
        settings.primary_reverse = False
        settings.secondary_reverse = False
        _set_outliner_sort_method(context, "ALPHA")
        return {"FINISHED"}


class OUTLINER_OT_outline_sorter_native_mode(Operator):
    bl_idname = "outliner.outline_sorter_native_mode"
    bl_label = "Blender標準ソートへ切替"
    bl_description = "アウトライナーの標準ソート方式（アルファベット順 / ソートなし）に切り替えます"
    bl_options = {"REGISTER", "UNDO"}

    method: EnumProperty(
        name="方式",
        items=[
            ("ALPHA", "標準アルファベット順", "Blender標準のアルファベット順"),
            ("NONE", "ソートなし（データ順）", "内部データ順で表示"),
        ],
        default="ALPHA",
    )

    def execute(self, context):
        _set_outliner_sort_method(context, self.method)
        return {"FINISHED"}


# ---------------------------------------------------------------------------
# UI
# ---------------------------------------------------------------------------

class OUTLINER_PT_outline_sorter_popover(Panel):
    bl_space_type = "OUTLINER"
    bl_region_type = "HEADER"
    bl_label = "Outline Sorter"
    bl_ui_units_x = 12

    def draw(self, context):
        layout = self.layout
        settings = context.scene.outline_sorter
        space = context.space_data
        if space and space.type == "OUTLINER":
            is_custom = space.sort_method == "CUSTOM"
        else:
            is_custom = bool(settings.primary_mode)

        # Current active chain summary
        box = layout.box()
        col = box.column(align=True)
        if is_custom and settings.primary_mode in SORT_CRITERIA_MAP:
            p_label = SORT_CRITERIA_MAP[settings.primary_mode][0]
            p_dir = "↓" if settings.primary_reverse else "↑"
            if settings.secondary_mode in SORT_CRITERIA_MAP:
                s_label = SORT_CRITERIA_MAP[settings.secondary_mode][0]
                s_dir = "↓" if settings.secondary_reverse else "↑"
                col.label(text=f"1: {p_label}{p_dir}  →  2: {s_label}{s_dir}")
            else:
                col.label(text=f"1: {p_label}{p_dir}")
        else:
            col.label(text="1回押し=親(1・青) / 2回押し=子(2・赤)")

        layout.separator()
        col = layout.column(align=True)
        col.label(text="ソート基準（クリックで 1 → 2）")
        for ident, label, _desc, icon in SORT_CRITERIA:
            is_primary = is_custom and settings.primary_mode == ident
            is_secondary = is_custom and settings.secondary_mode == ident

            row = col.row(align=True)
            if is_secondary:
                row.alert = True

            suffix = " [1: 親]" if is_primary else (" [2: 子]" if is_secondary else "")
            op = row.operator(
                OUTLINER_OT_outline_sorter_click.bl_idname,
                text=f"{label}{suffix}",
                icon=icon,
                depress=is_primary,
            )
            op.mode = ident

        layout.separator()
        col = layout.column(align=True)
        col.label(text="昇順 / 降順")
        row = col.row(align=True)
        op_p = row.operator(
            OUTLINER_OT_outline_sorter_toggle_reverse.bl_idname,
            text="1: 親 " + ("降順" if settings.primary_reverse else "昇順"),
            icon="SORT_DESC" if settings.primary_reverse else "SORT_ASC",
            depress=settings.primary_reverse,
        )
        op_p.target = "PRIMARY"

        sub = row.row(align=True)
        sub.enabled = bool(is_custom and settings.secondary_mode)
        if is_custom and settings.secondary_mode:
            sub.alert = True
        op_s = sub.operator(
            OUTLINER_OT_outline_sorter_toggle_reverse.bl_idname,
            text="2: 子 " + ("降順" if settings.secondary_reverse else "昇順"),
            icon="SORT_DESC" if settings.secondary_reverse else "SORT_ASC",
            depress=settings.secondary_reverse,
        )
        op_s.target = "SECONDARY"

        col.prop(settings, "sort_collections")
        prefs = get_prefs()
        if prefs is not None:
            col.prop(prefs, "auto_resort")

        layout.separator()
        col = layout.column(align=True)
        col.operator(
            OUTLINER_OT_outline_sorter_reapply.bl_idname,
            text="並べ替えを再適用",
            icon="FILE_REFRESH",
        )
        col.operator(
            OUTLINER_OT_outline_sorter_clear.bl_idname,
            text="選択をクリア（標準順へ）",
            icon="X",
        )
        op_none = col.operator(
            OUTLINER_OT_outline_sorter_native_mode.bl_idname,
            text="ソートなし（データ順）",
            icon="LOOP_BACK",
            depress=bool(space and space.type == "OUTLINER" and space.sort_method == "NONE"),
        )
        op_none.method = "NONE"

        _km, kmi = find_user_pie_keymap_item(context.window_manager.keyconfigs.user)
        if kmi is not None and kmi.active:
            layout.separator()
            layout.label(text=f"{kmi.to_string()}: パイメニュー（アウトライナー上）", icon="KEYINGSET")


class OUTLINER_MT_outline_sorter_pie(Menu):
    bl_idname = "OUTLINER_MT_outline_sorter_pie"
    bl_label = "Outline Sorter"

    def draw(self, context):
        pie = self.layout.menu_pie()
        space = context.space_data
        if not space or space.type != "OUTLINER" or space.display_mode not in {"VIEW_LAYER", "SCENES"}:
            # Keep the pie readable: one message instead of 8 dead buttons.
            pie.label(text="「ビューレイヤー」「シーン」表示でのみ使えます", icon="INFO")
            return

        settings = context.scene.outline_sorter
        is_custom = space.sort_method == "CUSTOM"

        def criterion(ident):
            label, _desc, icon = SORT_CRITERIA_MAP[ident]
            is_primary = is_custom and settings.primary_mode == ident
            is_secondary = is_custom and settings.secondary_mode == ident
            suffix = "  [1]" if is_primary else ("  [2]" if is_secondary else "")
            op = pie.operator(
                OUTLINER_OT_outline_sorter_click.bl_idname,
                text=label + suffix,
                icon=icon,
                depress=is_primary or is_secondary,
            )
            op.mode = ident

        # Pie order: W, E, S, N, NW, NE, SW, SE.
        criterion("TYPE")         # W
        criterion("NAME")         # E
        criterion("VERTICES")     # S
        criterion("VISIBILITY")   # N

        op = pie.operator(        # NW
            OUTLINER_OT_outline_sorter_toggle_reverse.bl_idname,
            text="1: 親 " + ("降順" if settings.primary_reverse else "昇順"),
            icon="SORT_DESC" if settings.primary_reverse else "SORT_ASC",
        )
        op.target = "PRIMARY"
        pie.operator(             # NE
            OUTLINER_OT_outline_sorter_reapply.bl_idname,
            text="再適用",
            icon="FILE_REFRESH",
        )
        pie.operator(             # SW
            OUTLINER_OT_outline_sorter_clear.bl_idname,
            text="クリア（標準順へ）",
            icon="X",
        )
        op = pie.operator(        # SE
            OUTLINER_OT_outline_sorter_native_mode.bl_idname,
            text="ソートなし（データ順）",
            icon="LOOP_BACK",
        )
        op.method = "NONE"


def draw_outliner_header_sorter(self, context):
    space = context.space_data
    if not space or space.display_mode not in {"VIEW_LAYER", "SCENES"}:
        return

    layout = self.layout
    settings = context.scene.outline_sorter
    is_custom = space.sort_method == "CUSTOM"

    row = layout.row(align=True)

    for ident, _label, _desc, icon in SORT_CRITERIA:
        is_primary = is_custom and settings.primary_mode == ident
        is_secondary = is_custom and settings.secondary_mode == ident

        sub = row.row(align=True)
        if is_secondary:
            # Distinct alert color (red/amber) for child sort (2).
            sub.alert = True

        btn_text = "1" if is_primary else ("2" if is_secondary else "")
        op = sub.operator(
            OUTLINER_OT_outline_sorter_click.bl_idname,
            text=btn_text,
            icon=icon,
            depress=is_primary,  # Accent blue highlight for parent sort (1).
        )
        op.mode = ident

    op_rev = row.operator(
        OUTLINER_OT_outline_sorter_toggle_reverse.bl_idname,
        text="",
        icon="SORT_DESC" if settings.primary_reverse else "SORT_ASC",
        depress=settings.primary_reverse,
    )
    op_rev.target = "PRIMARY"

    # With auto re-sort off, keep a one-click refresh in the header.
    if not _auto_resort_enabled():
        row.operator(
            OUTLINER_OT_outline_sorter_reapply.bl_idname,
            text="",
            icon="FILE_REFRESH",
        )

    row.popover(
        panel="OUTLINER_PT_outline_sorter_popover",
        text="",
    )


_CLASSES = (
    OutlineSorterPreferences,
    OutlineSorterSettings,
    OUTLINER_OT_outline_sorter_click,
    OUTLINER_OT_outline_sorter_toggle_reverse,
    OUTLINER_OT_outline_sorter_reapply,
    OUTLINER_OT_outline_sorter_clear,
    OUTLINER_OT_outline_sorter_native_mode,
    OUTLINER_PT_outline_sorter_popover,
    OUTLINER_MT_outline_sorter_pie,
)


# ---------------------------------------------------------------------------
# Keymap
# ---------------------------------------------------------------------------

_addon_keymaps = []


def _is_pie_kmi(kmi) -> bool:
    return (
        kmi.idname == "wm.call_menu_pie"
        and getattr(kmi.properties, "name", "") == OUTLINER_MT_outline_sorter_pie.bl_idname
    )


def find_user_pie_keymap_item(kc):
    """(keymap, item) of the pie shortcut.

    Prefer the user keyconfig so edits are saved; right after the add-on is
    enabled the user keyconfig is not refreshed yet, so fall back to ours.
    """
    km = kc.keymaps.get("Outliner")
    if km is not None:
        for kmi in km.keymap_items:
            if _is_pie_kmi(kmi):
                return km, kmi
    for km, kmi in _addon_keymaps:
        return km, kmi
    return None, None


def _register_keymap():
    kc = bpy.context.window_manager.keyconfigs.addon
    if kc is None:  # Background mode.
        return
    km = kc.keymaps.new(name="Outliner", space_type="OUTLINER")
    kmi = km.keymap_items.new("wm.call_menu_pie", type="S", value="PRESS", shift=True)
    kmi.properties.name = OUTLINER_MT_outline_sorter_pie.bl_idname
    _addon_keymaps.append((km, kmi))


def _unregister_keymap():
    for km, kmi in _addon_keymaps:
        try:
            km.keymap_items.remove(kmi)
        except (ReferenceError, RuntimeError):
            pass
    _addon_keymaps.clear()


def register():
    for cls in _CLASSES:
        bpy.utils.register_class(cls)
    bpy.types.Scene.outline_sorter = PointerProperty(type=OutlineSorterSettings)
    bpy.types.OUTLINER_HT_header.prepend(draw_outliner_header_sorter)
    bpy.app.handlers.depsgraph_update_post.append(_on_depsgraph_update)
    bpy.app.handlers.load_post.append(_on_load_post)
    _subscribe_msgbus()
    _register_keymap()


def unregister():
    global _auto_resort_pending
    _unregister_keymap()
    bpy.msgbus.clear_by_owner(_msgbus_owner)
    if _on_load_post in bpy.app.handlers.load_post:
        bpy.app.handlers.load_post.remove(_on_load_post)
    if _on_depsgraph_update in bpy.app.handlers.depsgraph_update_post:
        bpy.app.handlers.depsgraph_update_post.remove(_on_depsgraph_update)
    if bpy.app.timers.is_registered(auto_resort_tick):
        bpy.app.timers.unregister(auto_resort_tick)
    _auto_resort_pending = False

    bpy.types.OUTLINER_HT_header.remove(draw_outliner_header_sorter)
    if hasattr(bpy.types.Scene, "outline_sorter"):
        del bpy.types.Scene.outline_sorter
    for cls in reversed(_CLASSES):
        bpy.utils.unregister_class(cls)
