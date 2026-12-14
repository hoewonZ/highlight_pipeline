"""Visible quick choices for colour fields in the desktop editors."""

import re
import tkinter as tk
from tkinter import colorchooser, ttk

TEXT_COLORS = ('#FFFFFF', '#FFD54F', '#FF595E', '#77CFFF')
OUTLINE_COLORS = ('#19120E', '#FFFFFF', '#26345D', '#7C2331')
PLAYER_COLORS = ('#185FA5', '#D85A30', '#0F8068', '#8052B8')


class ColorSwatches(ttk.Frame):
    def __init__(self, parent, variable, colors, on_change=None):
        super().__init__(parent)
        self.variable = variable
        self.buttons = []
        self.on_change = on_change
        self.colors = colors
        for color in colors:
            button = tk.Button(self, width=2, bg=color, activebackground=color, bd=2,
                               command=lambda value=color: self.choose(value))
            button.pack(side='left', padx=(0, 3))
            self.buttons.append(button)
        self.custom = ttk.Button(self, command=self.choose_custom, width=10)
        self.custom.pack(side='left')
        self.buttons.append(self.custom)
        self.trace = variable.trace_add('write', self.update_sample)
        self.bind('<Destroy>', self.remove_trace, add=True)
        self.update_sample()

    def update_sample(self, *_):
        value = self.variable.get().upper()
        for button, color in zip(self.buttons, self.colors):
            button.configure(relief='sunken' if value == color else 'raised')
        if re.fullmatch(r'#[0-9A-F]{6}', value):
            self.custom.configure(text=value)
        else:
            self.custom.configure(text='自定义…')

    def remove_trace(self, event):
        if event.widget is self:
            self.variable.trace_remove('write', self.trace)

    def choose(self, value):
        self.variable.set(value.upper())
        if self.on_change:
            self.on_change()

    def choose_custom(self):
        current = self.variable.get()
        if not re.fullmatch(r'#[\da-fA-F]{6}', current):
            current = self.colors[0]
        _, color = colorchooser.askcolor(parent=self, color=current, title='自定义颜色')
        if color:
            self.choose(color)
