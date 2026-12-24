"""The same persistent reply keyboard for all authorized family members."""
from aiogram.types import KeyboardButton, ReplyKeyboardMarkup

MAIN_KB = ReplyKeyboardMarkup(
    keyboard=[
        [KeyboardButton(text="Сегодня"), KeyboardButton(text="Завтра")],
        [KeyboardButton(text="Неделя"), KeyboardButton(text="Изменения")],
        [KeyboardButton(text="Семья"), KeyboardButton(text="Добавить")],
        [KeyboardButton(text="Отпуска"), KeyboardButton(text="Каникулы")],
        [KeyboardButton(text="🩺 Дежурства")],
        [KeyboardButton(text="♾ Постоянные занятия"), KeyboardButton(text="Правка")],
        [KeyboardButton(text="🌤 Погода"), KeyboardButton(text="Настройки"), KeyboardButton(text="Помощь")],
    ],
    resize_keyboard=True,
    is_persistent=True,
)
