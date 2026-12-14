"""Editor for the shared player roster and PNG directories."""
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from pipeline.color_swatches import ColorSwatches, PLAYER_COLORS
from pipeline.player_settings import load_player_settings, save_player_settings
from pipeline.player_profiles import get_profile, save_profile


def edit_player_settings(parent, *, profile_slot=None):
    try:
        settings = load_player_settings() if profile_slot is None else get_profile(profile_slot)
    except (OSError, ValueError) as exc:
        messagebox.showerror('读取全局玩家配置失败', str(exc), parent=parent)
        return False

    dialog = tk.Toplevel(parent)
    dialog.title('全局玩家与表情' if profile_slot is None else f'编辑玩家配置 {profile_slot}')
    dialog.transient(parent)
    panel = ttk.Frame(dialog, padding=12)
    panel.pack(fill='both', expand=True)
    panel.columnconfigure(1, weight=1)
    offset = int(profile_slot is not None)
    panel.rowconfigure(1 + offset, weight=1)
    default_directory = tk.StringVar(master=dialog, value=settings['expression_directory'])

    def choose_directory(variable):
        path = filedialog.askdirectory(parent=dialog, initialdir=variable.get() or None)
        if path:
            variable.set(path)

    if offset:
        profile_name = tk.StringVar(master=dialog, value=settings['name'])
        ttk.Label(panel, text='配置名称').grid(row=0, column=0, sticky='w', pady=(0, 6))
        ttk.Entry(panel, textvariable=profile_name).grid(row=0, column=1, sticky='ew', padx=6, pady=(0, 6))
    ttk.Label(panel, text='共用表情 PNG 目录').grid(row=offset, column=0, sticky='w')
    ttk.Entry(panel, textvariable=default_directory, width=48).grid(row=offset, column=1, sticky='ew', padx=6)
    ttk.Button(panel, text='浏览…', command=lambda: choose_directory(default_directory)).grid(row=offset, column=2)

    columns = [('name', '玩家名称', 125), ('color', '颜色', 80), ('expression_directory', '专用表情目录', 230)]
    if offset:
        columns.append(('companion_expression_directory', '陪伴表情目录', 190))
    roster = ttk.Treeview(panel, columns=[column[0] for column in columns], show='headings',
                          height=6, selectmode='browse')
    for column, title, width in columns:
        roster.heading(column, text=title)
        roster.column(column, width=width, stretch=column.endswith('directory'))
    roster.grid(row=1 + offset, column=0, columnspan=3, sticky='nsew', pady=9)
    roster_scroll = ttk.Scrollbar(panel, orient='vertical', command=roster.yview)
    roster.configure(yscrollcommand=roster_scroll.set)
    roster_scroll.grid(row=1 + offset, column=3, sticky='ns', pady=9)

    name, color, directory = (tk.StringVar(master=dialog) for _ in range(3))
    color.set('#185fa5')
    for row, label, variable in ((2, '玩家名称', name), (3, '玩家颜色', color), (4, '专用表情 PNG 目录', directory)):
        ttk.Label(panel, text=label).grid(row=row + offset, column=0, sticky='w', pady=3)
        ttk.Entry(panel, textvariable=variable).grid(row=row + offset, column=1, sticky='ew', padx=6)

    ColorSwatches(panel, color, PLAYER_COLORS).grid(row=3 + offset, column=2, sticky='w')
    color_sample = tk.Label(panel, text='玩家标记', width=9)
    color_sample.grid(row=3 + offset, column=3, padx=(6, 0))

    def update_color_sample(*_):
        try:
            red, green, blue = dialog.winfo_rgb(color.get())
        except tk.TclError:
            return
        color_sample.configure(bg=color.get(), fg='black' if .299 * red + .587 * green + .114 * blue > 36000 else 'white')

    color.trace_add('write', update_color_sample)
    update_color_sample()
    ttk.Button(panel, text='浏览…', command=lambda: choose_directory(directory)).grid(row=4 + offset, column=2)
    ttk.Label(panel, text='专用目录留空时使用共用目录。').grid(row=5 + 2 * offset, column=1, sticky='w', padx=6)

    fields = {'name': name, 'color': color, 'expression_directory': directory}
    if offset:
        companion = tk.StringVar(master=dialog)
        fields['companion_expression_directory'] = companion
        ttk.Label(panel, text='陪伴表情 PNG 目录').grid(row=6, column=0, sticky='w', pady=3)
        ttk.Entry(panel, textvariable=companion).grid(row=6, column=1, sticky='ew', padx=6)
        ttk.Button(panel, text='浏览…', command=lambda: choose_directory(companion)).grid(row=6, column=2)
    players = {}
    active = None

    def save_row():
        nonlocal active
        player = {key: variable.get().strip() for key, variable in fields.items()}
        if active is None and not player['name']:
            return
        if active is None:
            active = roster.insert('', 'end')
        players[active] = player
        roster.item(active, values=tuple(player.values()))

    def select_player(_event=None):
        nonlocal active
        selection = roster.selection()
        if selection and selection[0] != active:
            save_row()
            active = selection[0]
            for key, variable in fields.items():
                variable.set(players[active].get(key, ''))

    def clear_fields():
        for key, variable in fields.items():
            variable.set('#185fa5' if key == 'color' else '')

    def new_player():
        nonlocal active
        save_row()
        if active is not None:
            roster.selection_remove(active)
        active = None
        clear_fields()

    def remove_player():
        nonlocal active
        if active is not None:
            roster.delete(active)
            del players[active]
            active = None
            clear_fields()

    saved = False

    def save():
        nonlocal saved
        save_row()
        try:
            data = {'expression_directory': default_directory.get(),
                    'players': [players[key] for key in roster.get_children()]}
            if profile_slot is None:
                save_player_settings(data, expected=settings)
            else:
                save_profile(profile_slot, {'name': profile_name.get(), **data}, expected=settings)
        except (OSError, ValueError) as exc:
            messagebox.showerror('保存全局玩家配置失败', str(exc), parent=dialog)
            return
        saved = True
        dialog.destroy()

    roster.bind('<<TreeviewSelect>>', select_player)
    for player in settings['players']:
        key = roster.insert('', 'end', values=[player.get(field, '') for field in fields])
        players[key] = player

    actions = ttk.Frame(panel)
    actions.grid(row=6 + 2 * offset, column=0, columnspan=3, sticky='ew', pady=(10, 0))
    ttk.Button(actions, text='新建玩家', command=new_player).pack(side='left')
    ttk.Button(actions, text='删除选中玩家', command=remove_player).pack(side='left', padx=6)
    ttk.Button(actions, text='保存配置' if offset else '保存全局配置', command=save).pack(side='right')
    ttk.Button(actions, text='取消', command=dialog.destroy).pack(side='right', padx=6)
    previous_grab = parent.grab_current()
    dialog.grab_set()
    try:
        dialog.wait_window()
    finally:
        if previous_grab is not None and previous_grab.winfo_exists():
            previous_grab.grab_set()
    return saved
