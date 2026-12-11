import re
from collections import defaultdict

import bpy
from bpy.props import BoolProperty, EnumProperty, PointerProperty, StringProperty
from bpy.types import Operator, Panel, PropertyGroup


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
    ("VERTICES", "頂点数", "メッシュの頂点数が多い順に並べ替え", "SORTSIZE"),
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


def _object_vertex_count(obj: bpy.types.Object) -> int:
    if obj.type == "MESH" and obj.data is not None:
        return len(obj.data.vertices)
    return -1


def _object_is_hidden(obj: bpy.types.Object) -> bool:
    return bool(obj.hide_viewport or obj.hide_get())


def _single_criterion_key(obj: bpy.types.Object, mode: str):
    """Return a comparable key for a single sort criterion (without fallback tie-breaker)."""
    if mode == "TYPE":
        return (_OBJECT_TYPE_ORDER.get(obj.type, 99), obj.type)
    if mode == "VISIBILITY":
        return 1 if _object_is_hidden(obj) else 0
    if mode == "VERTICES":
        return -_object_vertex_count(obj)
    # Default: NAME
    return natural_key(obj.name)


def sort_object_pairs(pairs, primary: str, secondary: str, primary_rev: bool, secondary_rev: bool):
    """Multi-stage stable sort: secondary (with tie-break) first, then primary."""
    result = list(pairs)

    # Final deterministic tie-breaker by natural name.
    result.sort(key=lambda item: natural_key(item[0].name))

    # Stage 2: child sort (applied before parent sort because Python's sort is stable).
    if secondary and secondary in SORT_CRITERIA_MAP:
        result.sort(
            key=lambda item: _single_criterion_key(item[0], secondary),
            reverse=secondary_rev,
        )

    # Stage 1: parent sort.
    if primary and primary in SORT_CRITERIA_MAP:
        result.sort(
            key=lambda item: _single_criterion_key(item[0], primary),
            reverse=primary_rev,
        )

    return result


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


def apply_custom_sort(scene: bpy.types.Scene):
    """Write sort_index / parented_sort_index on all editable collections in the scene."""
    settings = scene.outline_sorter
    primary = settings.primary_mode
    secondary = settings.secondary_mode
    primary_rev = settings.primary_reverse
    secondary_rev = settings.secondary_reverse
    sort_collections = settings.sort_collections

    for col in iter_scene_collections(scene.collection):
        # Skip non-overridden linked collections (read-only).
        if col.library is not None and col.override_library is None:
            continue

        # 1. Sort objects in this collection.
        pairs = list(zip(col.objects, col.collection_objects))
        if pairs:
            pairs_sorted = sort_object_pairs(
                pairs,
                primary=primary,
                secondary=secondary,
                primary_rev=primary_rev,
                secondary_rev=secondary_rev,
            )
            for idx, (_obj, col_obj) in enumerate(pairs_sorted):
                col_obj.sort_index = idx

            # Assign contiguous parented_sort_index per parent group.
            by_parent = defaultdict(list)
            for obj, col_obj in pairs_sorted:
                parent_ptr = obj.parent.as_pointer() if obj.parent else 0
                if parent_ptr:
                    by_parent[parent_ptr].append(col_obj)
            for sibling_list in by_parent.values():
                for idx, col_obj in enumerate(sibling_list):
                    col_obj.parented_sort_index = idx

        # 2. Sort child collections in this collection (optional).
        if sort_collections:
            child_pairs = list(zip(col.children, col.collection_children))
            if child_pairs:
                child_pairs_sorted = sorted(
                    child_pairs,
                    key=lambda item: natural_key(item[0].name),
                    reverse=primary_rev,
                )
                for idx, (_child_col, col_child) in enumerate(child_pairs_sorted):
                    col_child.sort_index = idx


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
        description="サブコレクション同士も名前順で並べ替えます",
        default=True,
    )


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

        apply_custom_sort(context.scene)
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
            apply_custom_sort(context.scene)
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

        layout.separator()
        col = layout.column(align=True)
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

    row.popover(
        panel="OUTLINER_PT_outline_sorter_popover",
        text="",
    )


_CLASSES = (
    OutlineSorterSettings,
    OUTLINER_OT_outline_sorter_click,
    OUTLINER_OT_outline_sorter_toggle_reverse,
    OUTLINER_OT_outline_sorter_clear,
    OUTLINER_OT_outline_sorter_native_mode,
    OUTLINER_PT_outline_sorter_popover,
)


def register():
    for cls in _CLASSES:
        bpy.utils.register_class(cls)
    bpy.types.Scene.outline_sorter = PointerProperty(type=OutlineSorterSettings)
    bpy.types.OUTLINER_HT_header.prepend(draw_outliner_header_sorter)


def unregister():
    bpy.types.OUTLINER_HT_header.remove(draw_outliner_header_sorter)
    if hasattr(bpy.types.Scene, "outline_sorter"):
        del bpy.types.Scene.outline_sorter
    for cls in reversed(_CLASSES):
        bpy.utils.unregister_class(cls)
