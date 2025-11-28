#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
Парсер XML файлов 1С (формат "Конвертация данных 2.0") в CSV.

Извлекает объекты из XML и создаёт отдельный CSV файл для каждого типа объекта.
Поддерживает большие файлы (потоковый парсинг), логирование и продолжение работы.

Использование:
    python data_from_xml_1c_to_csv.py <xml_file> [--start-line N] [--clear-output]

Примеры:
    python data_from_xml_1c_to_csv.py temp_bp_erp.xml
    python data_from_xml_1c_to_csv.py temp_bp_erp.xml --clear-output
    python data_from_xml_1c_to_csv.py temp_bp_erp.xml --start-line 19436
    python data_from_xml_1c_to_csv.py temp_bp_erp.xml --start-line 19436 --clear-output
"""

import argparse
import csv
import os
import sys
import shutil
import logging
import time
from datetime import datetime
from pathlib import Path
from typing import Dict, Set
from collections import defaultdict

from lxml import etree


# Константы
OUTPUT_DIR = "output"
LOGS_DIR = "logs"
CSV_DELIMITER = ";"
CSV_ENCODING = "utf-8"
EMPTY_VALUE = "NULL"
EMPTY_DATE = "0001-01-01T00:00:00"
LOG_FLUSH_INTERVAL = 100  # Записывать в лог каждые N объектов


class CSVManager:
    """
    Управляет CSV файлами для разных типов объектов.
    Поддерживает динамическое добавление колонок и дозапись.
    """
    
    def __init__(self, output_dir: str):
        self.output_dir = Path(output_dir)
        self.output_dir.mkdir(parents=True, exist_ok=True)
        
        # Словарь: тип объекта -> {columns: set, file_handle: TextIO, writer: csv.writer}
        self.files: Dict[str, dict] = {}
        # Словарь: тип объекта -> список строк для записи (буфер)
        self.buffers: Dict[str, list] = defaultdict(list)
        # Словарь: тип объекта -> порядок колонок
        self.column_orders: Dict[str, list] = {}
        
    def _get_csv_path(self, object_type: str) -> Path:
        """Возвращает путь к CSV файлу для типа объекта."""
        # Заменяем недопустимые символы в имени файла
        safe_name = object_type.replace("/", "_").replace("\\", "_")
        return self.output_dir / f"{safe_name}.csv"
    
    def _load_existing_columns(self, object_type: str) -> list:
        """Загружает существующие колонки из CSV файла."""
        csv_path = self._get_csv_path(object_type)
        if csv_path.exists():
            try:
                with open(csv_path, 'r', encoding=CSV_ENCODING) as f:
                    reader = csv.reader(f, delimiter=CSV_DELIMITER)
                    header = next(reader, None)
                    if header:
                        return header
            except Exception:
                pass
        return []
    
    def _init_file(self, object_type: str, columns: Set[str]) -> None:
        """Инициализирует или открывает CSV файл для типа объекта."""
        csv_path = self._get_csv_path(object_type)
        
        # Загружаем существующие колонки
        existing_columns = self._load_existing_columns(object_type)
        
        if existing_columns:
            # Файл существует - дозаписываем
            # Объединяем существующие колонки с новыми
            all_columns = existing_columns.copy()
            for col in sorted(columns):
                if col not in all_columns:
                    all_columns.append(col)
            
            self.column_orders[object_type] = all_columns
            
            # Если добавились новые колонки - нужно перезаписать файл с новым заголовком
            if set(all_columns) != set(existing_columns):
                self._rewrite_with_new_columns(object_type, existing_columns, all_columns)
            
            # Открываем для дозаписи
            file_handle = open(csv_path, 'a', encoding=CSV_ENCODING, newline='')
            writer = csv.writer(file_handle, delimiter=CSV_DELIMITER, quoting=csv.QUOTE_MINIMAL)
        else:
            # Новый файл
            all_columns = sorted(columns)
            self.column_orders[object_type] = all_columns
            
            file_handle = open(csv_path, 'w', encoding=CSV_ENCODING, newline='')
            writer = csv.writer(file_handle, delimiter=CSV_DELIMITER, quoting=csv.QUOTE_MINIMAL)
            writer.writerow(all_columns)  # Записываем заголовок
            file_handle.flush()
        
        self.files[object_type] = {
            'file_handle': file_handle,
            'writer': writer,
            'columns': set(all_columns)
        }
    
    def _rewrite_with_new_columns(self, object_type: str, old_columns: list, new_columns: list) -> None:
        """Перезаписывает CSV файл с новыми колонками."""
        csv_path = self._get_csv_path(object_type)
        temp_path = csv_path.with_suffix('.csv.tmp')
        
        # Читаем старые данные и записываем с новыми колонками
        with open(csv_path, 'r', encoding=CSV_ENCODING) as old_file:
            reader = csv.DictReader(old_file, delimiter=CSV_DELIMITER)
            
            with open(temp_path, 'w', encoding=CSV_ENCODING, newline='') as new_file:
                writer = csv.writer(new_file, delimiter=CSV_DELIMITER, quoting=csv.QUOTE_MINIMAL)
                writer.writerow(new_columns)
                
                for row in reader:
                    new_row = []
                    for col in new_columns:
                        new_row.append(row.get(col, EMPTY_VALUE))
                    writer.writerow(new_row)
        
        # Заменяем файл
        os.replace(temp_path, csv_path)
    
    def write_object(self, object_type: str, properties: Dict[str, str]) -> None:
        """Записывает объект в соответствующий CSV файл."""
        columns = set(properties.keys())
        
        # Инициализируем файл, если ещё не открыт
        if object_type not in self.files:
            self._init_file(object_type, columns)
        
        file_info = self.files[object_type]
        current_columns = file_info['columns']
        
        # Проверяем, есть ли новые колонки
        new_columns = columns - current_columns
        if new_columns:
            # Закрываем файл, перезаписываем с новыми колонками, открываем заново
            file_info['file_handle'].close()
            
            old_order = self.column_orders[object_type]
            new_order = old_order + sorted(new_columns)
            self._rewrite_with_new_columns(object_type, old_order, new_order)
            
            self.column_orders[object_type] = new_order
            
            # Открываем для дозаписи
            csv_path = self._get_csv_path(object_type)
            file_handle = open(csv_path, 'a', encoding=CSV_ENCODING, newline='')
            writer = csv.writer(file_handle, delimiter=CSV_DELIMITER, quoting=csv.QUOTE_MINIMAL)
            
            self.files[object_type] = {
                'file_handle': file_handle,
                'writer': writer,
                'columns': set(new_order)
            }
            file_info = self.files[object_type]
        
        # Формируем строку в правильном порядке колонок
        row = []
        for col in self.column_orders[object_type]:
            row.append(properties.get(col, EMPTY_VALUE))
        
        # Записываем
        file_info['writer'].writerow(row)
        file_info['file_handle'].flush()  # Неблокирующая запись - сразу сбрасываем буфер
    
    def close_all(self) -> None:
        """Закрывает все открытые файлы."""
        for file_info in self.files.values():
            try:
                file_info['file_handle'].close()
            except Exception:
                pass
        self.files.clear()


class XMLParser:
    """
    Парсер XML файлов 1С в формате "Конвертация данных 2.0".
    Использует потоковый парсинг для обработки больших файлов.
    """
    
    def __init__(self, xml_path: str, csv_manager: CSVManager, logger: logging.Logger):
        self.xml_path = Path(xml_path)
        self.csv_manager = csv_manager
        self.logger = logger
        self.objects_processed = 0
        self.tabular_rows_processed = 0
        self.current_line = 0
        
    def _extract_value(self, element: etree._Element) -> str:
        """Извлекает значение из элемента Свойство."""
        # Ищем элемент Значение
        value_elem = element.find("Значение")
        if value_elem is not None:
            return value_elem.text.strip() if value_elem.text else EMPTY_VALUE
        
        # Ищем элемент Пусто
        empty_elem = element.find("Пусто")
        if empty_elem is not None:
            # Проверяем тип свойства для определения формата пустого значения
            prop_type = element.get("Тип", "")
            if "Дата" in prop_type:
                return EMPTY_DATE
            return EMPTY_VALUE
        
        # Если есть вложенная Ссылка - извлекаем из неё
        ref_elem = element.find("Ссылка")
        if ref_elem is not None:
            return self._extract_reference_value(ref_elem)
        
        return EMPTY_VALUE
    
    def _extract_reference_value(self, ref_elem: etree._Element) -> str:
        """Извлекает значение из элемента Ссылка (вложенный объект)."""
        # Ищем УникальныйИдентификатор или первое свойство со значением
        for prop in ref_elem.findall("Свойство"):
            prop_name = prop.get("Имя", "")
            if "УникальныйИдентификатор" in prop_name or prop_name == "GUID":
                value_elem = prop.find("Значение")
                if value_elem is not None and value_elem.text:
                    return value_elem.text.strip()
            
            # Если не GUID, берём первое непустое значение
            value_elem = prop.find("Значение")
            if value_elem is not None and value_elem.text:
                return value_elem.text.strip()
        
        return EMPTY_VALUE
    
    def _extract_owner_info(self, obj_elem: etree._Element, properties: Dict[str, str]) -> Dict[str, str]:
        """
        Извлекает информацию о владельце из элемента Объект.
        
        Args:
            obj_elem: XML элемент Объект
            properties: Уже извлечённые свойства объекта
            
        Returns:
            Словарь с ключами _ВладелецGUID, _ВладелецНаименование, _ВладелецКод
        """
        owner_info = {"_ВладелецGUID": EMPTY_VALUE}
        
        # Ищем элемент Ссылка на первом уровне для GUID
        ref_elem = obj_elem.find("Ссылка")
        if ref_elem is not None:
            for prop in ref_elem.findall("Свойство"):
                prop_name = prop.get("Имя", "").strip("{}")
                if "УникальныйИдентификатор" in prop_name or prop_name == "GUID":
                    value_elem = prop.find("Значение")
                    if value_elem is not None and value_elem.text:
                        owner_info["_ВладелецGUID"] = value_elem.text.strip()
                        break
        
        # Добавляем Наименование и Код из свойств объекта, если они есть
        if "Наименование" in properties:
            owner_info["_ВладелецНаименование"] = properties["Наименование"]
        
        if "Код" in properties:
            owner_info["_ВладелецКод"] = properties["Код"]
        
        return owner_info
    
    def _process_tabular_part(self, tabular_elem: etree._Element, object_type: str, owner_info: Dict[str, str]) -> int:
        """
        Обрабатывает одну табличную часть объекта.
        
        Args:
            tabular_elem: XML элемент ТабличнаяЧасть
            object_type: Тип родительского объекта
            owner_info: Информация о владельце (_ВладелецGUID, _ВладелецНаименование, _ВладелецКод)
            
        Returns:
            Количество обработанных записей
        """
        tabular_name = tabular_elem.get("Имя", "unknown")
        # Формируем тип для CSV файла: ТипОбъекта.ИмяТабличнойЧасти
        tabular_type = f"{object_type}.{tabular_name}"
        
        records_count = 0
        
        # Обрабатываем все записи (<Запись>) в табличной части
        for record_elem in tabular_elem.findall("Запись"):
            # Извлекаем свойства записи
            properties = self._extract_properties_from_element(record_elem)
            
            # Добавляем информацию о владельце
            properties.update(owner_info)
            
            # Записываем в CSV
            self.csv_manager.write_object(tabular_type, properties)
            records_count += 1
        
        return records_count
    
    def _extract_properties_from_element(self, element: etree._Element, prefix: str = "") -> Dict[str, str]:
        """Извлекает свойства из элемента (Объект или Ссылка)."""
        properties = {}
        
        for child in element:
            tag = etree.QName(child).localname if isinstance(child.tag, str) else child.tag
            
            if tag == "Свойство":
                prop_name = child.get("Имя", "unknown")
                # Убираем фигурные скобки из имени
                prop_name = prop_name.strip("{}")
                
                full_name = f"{prefix}{prop_name}" if prefix else prop_name
                properties[full_name] = self._extract_value(child)
                
            elif tag == "Ссылка":
                # Извлекаем свойства из Ссылка
                ref_props = self._extract_properties_from_element(child, prefix)
                properties.update(ref_props)
                
            elif tag == "ТабличнаяЧасть":
                # Игнорируем табличные части (пока)
                continue
        
        return properties
    
    def _process_object(self, obj_elem: etree._Element) -> None:
        """Обрабатывает один элемент Объект."""
        object_type = obj_elem.get("Тип", "unknown")
        
        # Извлекаем свойства (без метаданных _ИмяПравила и _Нпп)
        properties = self._extract_properties_from_element(obj_elem)
        
        # Извлекаем информацию о владельце для табличных частей
        owner_info = self._extract_owner_info(obj_elem, properties)
        
        # Записываем в CSV
        self.csv_manager.write_object(object_type, properties)
        
        self.objects_processed += 1
        
        # Обрабатываем табличные части
        for child in obj_elem:
            tag = etree.QName(child).localname if isinstance(child.tag, str) else child.tag
            if tag == "ТабличнаяЧасть":
                records_count = self._process_tabular_part(child, object_type, owner_info)
                self.tabular_rows_processed += records_count
        
        # Логируем прогресс
        if self.objects_processed % LOG_FLUSH_INTERVAL == 0:
            self.logger.info(
                f"Обработано объектов: {self.objects_processed}, "
                f"строк ТЧ: {self.tabular_rows_processed}, "
                f"последняя строка XML: {self.current_line}, "
                f"текущий тип: {object_type}"
            )
    
    def parse(self, start_line: int = 0) -> None:
        """
        Парсит XML файл и извлекает объекты.
        
        Args:
            start_line: Номер строки, с которой начать обработку (для продолжения)
        """
        self.logger.info(f"Начало парсинга файла: {self.xml_path}")
        self.logger.info(f"Стартовая строка: {start_line}")
        
        # Используем iterparse для потокового чтения
        context = etree.iterparse(
            str(self.xml_path),
            events=('end',),
            tag='Объект',
            encoding='utf-8'
        )
        
        try:
            for event, elem in context:
                # Получаем номер строки
                self.current_line = elem.sourceline if hasattr(elem, 'sourceline') else 0
                
                # Пропускаем объекты до стартовой строки
                if self.current_line < start_line:
                    # Очищаем память
                    elem.clear()
                    while elem.getprevious() is not None:
                        del elem.getparent()[0]
                    continue
                
                # Обрабатываем объект
                try:
                    self._process_object(elem)
                except Exception as e:
                    self.logger.error(
                        f"Ошибка обработки объекта на строке {self.current_line}: {e}"
                    )
                
                # Очищаем память (важно для больших файлов)
                elem.clear()
                while elem.getprevious() is not None:
                    del elem.getparent()[0]
                    
        except etree.XMLSyntaxError as e:
            self.logger.error(f"Ошибка синтаксиса XML: {e}")
            raise
        finally:
            del context
        
        self.logger.info(
            f"Парсинг завершён. Всего обработано объектов: {self.objects_processed}, "
            f"строк табличных частей: {self.tabular_rows_processed}, "
            f"последняя строка: {self.current_line}"
        )


def _is_empty_value(value: str) -> bool:
    """
    Проверяет, является ли значение "пустым" для целей фильтрации.
    
    Пустыми считаются:
    - NULL
    - Пустая дата (0001-01-01T00:00:00)
    - Булево false
    - Пустая строка
    """
    if not value:
        return True
    value_lower = value.strip().lower()
    return value_lower in ('null', '0001-01-01t00:00:00', 'false', '')


def remove_empty_rows_from_csv_files(output_dir: str, logger: logging.Logger) -> None:
    """
    Удаляет пустые строки из всех CSV файлов в директории.
    
    Правила удаления:
    1. Если есть колонки "Наименование" и "Код" и обе NULL - строка удаляется
    2. Если есть только колонка "Наименование" (колонки "Код" нет) и она NULL - строка удаляется
    3. Если нет колонок "Код" и "Наименование", но все остальные значения пустые 
       (пустые даты и false булево считаются пустыми) - строка удаляется
    4. Для файлов *.ДополнительныеРеквизиты.csv: если колонка "Значение" пустая - строка удаляется
    """
    output_path = Path(output_dir)
    csv_files = list(output_path.glob("*.csv"))
    
    if not csv_files:
        logger.info("Нет CSV файлов для удаления пустых строк")
        return
    
    logger.info(f"Начало удаления пустых строк из {len(csv_files)} файлов...")
    total_rows_removed = 0
    
    for csv_file in csv_files:
        try:
            # Читаем файл
            with open(csv_file, 'r', encoding=CSV_ENCODING) as f:
                reader = csv.reader(f, delimiter=CSV_DELIMITER)
                header = next(reader, None)
                if not header:
                    continue
                
                rows = list(reader)
            
            original_count = len(rows)
            
            # Определяем наличие колонок "Наименование" и "Код"
            has_name = "Наименование" in header
            has_code = "Код" in header
            name_idx = header.index("Наименование") if has_name else -1
            code_idx = header.index("Код") if has_code else -1
            
            # Проверяем, является ли файл табличной частью ДополнительныеРеквизиты
            is_dop_rekvizity = csv_file.name.endswith(".ДополнительныеРеквизиты.csv")
            has_value_col = "Значение" in header
            value_idx = header.index("Значение") if has_value_col else -1
            
            # Фильтруем строки
            filtered_rows = []
            for row in rows:
                # Расширяем row до размера header если нужно
                while len(row) < len(header):
                    row.append(EMPTY_VALUE)
                
                should_remove = False
                
                # Case 4: Для ДополнительныеРеквизиты - удаляем если "Значение" пустое
                if is_dop_rekvizity and has_value_col:
                    value_val = row[value_idx] if value_idx < len(row) else EMPTY_VALUE
                    if _is_empty_value(value_val):
                        should_remove = True
                
                # Стандартные правила (если ещё не удалено)
                if not should_remove:
                    if has_name and has_code:
                        # Case 1: Есть обе колонки "Наименование" и "Код"
                        # Удаляем если обе пустые
                        name_val = row[name_idx] if name_idx < len(row) else EMPTY_VALUE
                        code_val = row[code_idx] if code_idx < len(row) else EMPTY_VALUE
                        if _is_empty_value(name_val) and _is_empty_value(code_val):
                            should_remove = True
                            
                    elif has_name and not has_code:
                        # Case 2: Есть только "Наименование" (нет "Код")
                        # Удаляем если "Наименование" пустое
                        name_val = row[name_idx] if name_idx < len(row) else EMPTY_VALUE
                        if _is_empty_value(name_val):
                            should_remove = True
                            
                    elif not has_name and not has_code:
                        # Case 3: Нет ни "Код" ни "Наименование"
                        # Удаляем если все значения пустые
                        all_empty = all(_is_empty_value(val) for val in row)
                        if all_empty:
                            should_remove = True
                
                if not should_remove:
                    filtered_rows.append(row)
            
            rows_removed = original_count - len(filtered_rows)
            total_rows_removed += rows_removed
            
            # Перезаписываем файл только если были удалены строки
            if rows_removed > 0:
                with open(csv_file, 'w', encoding=CSV_ENCODING, newline='') as f:
                    writer = csv.writer(f, delimiter=CSV_DELIMITER, quoting=csv.QUOTE_MINIMAL)
                    writer.writerow(header)
                    writer.writerows(filtered_rows)
                
                logger.info(
                    f"  {csv_file.name}: удалено {rows_removed} пустых строк "
                    f"(было {original_count}, стало {len(filtered_rows)})"
                )
            else:
                logger.info(f"  {csv_file.name}: пустых строк не найдено ({original_count} строк)")
                
        except Exception as e:
            logger.error(f"Ошибка обработки файла {csv_file.name}: {e}")
    
    logger.info(f"Удаление пустых строк завершено. Всего удалено: {total_rows_removed}")


def remove_duplicates_from_csv_files(output_dir: str, logger: logging.Logger) -> None:
    """
    Удаляет дубликаты из всех CSV файлов в директории.
    Дубликаты определяются по всем колонкам (полное совпадение строки).
    """
    output_path = Path(output_dir)
    csv_files = list(output_path.glob("*.csv"))
    
    if not csv_files:
        logger.info("Нет CSV файлов для обработки дубликатов")
        return
    
    logger.info(f"Начало удаления дубликатов из {len(csv_files)} файлов...")
    total_duplicates_removed = 0
    
    for csv_file in csv_files:
        try:
            # Читаем файл
            with open(csv_file, 'r', encoding=CSV_ENCODING) as f:
                reader = csv.reader(f, delimiter=CSV_DELIMITER)
                header = next(reader, None)
                if not header:
                    continue
                
                rows = list(reader)
            
            original_count = len(rows)
            
            # Удаляем дубликаты (сохраняем порядок)
            seen = set()
            unique_rows = []
            for row in rows:
                row_tuple = tuple(row)
                if row_tuple not in seen:
                    seen.add(row_tuple)
                    unique_rows.append(row)
            
            duplicates_removed = original_count - len(unique_rows)
            total_duplicates_removed += duplicates_removed
            
            # Перезаписываем файл только если были дубликаты
            if duplicates_removed > 0:
                with open(csv_file, 'w', encoding=CSV_ENCODING, newline='') as f:
                    writer = csv.writer(f, delimiter=CSV_DELIMITER, quoting=csv.QUOTE_MINIMAL)
                    writer.writerow(header)
                    writer.writerows(unique_rows)
                
                logger.info(
                    f"  {csv_file.name}: удалено {duplicates_removed} дубликатов "
                    f"(было {original_count}, стало {len(unique_rows)})"
                )
            else:
                logger.info(f"  {csv_file.name}: дубликатов не найдено ({original_count} строк)")
                
        except Exception as e:
            logger.error(f"Ошибка обработки файла {csv_file.name}: {e}")
    
    logger.info(f"Удаление дубликатов завершено. Всего удалено: {total_duplicates_removed}")


def sort_csv_files(output_dir: str, logger: logging.Logger) -> None:
    """
    Сортирует строки во всех CSV файлах в директории.
    
    Порядок сортировки:
    1. GUID (возрастание)
    2. Наименование или _ВладелецНаименование (возрастание) - если есть
    3. Код или _ВладелецКод (возрастание) - если есть
    """
    output_path = Path(output_dir)
    csv_files = list(output_path.glob("*.csv"))
    
    if not csv_files:
        logger.info("Нет CSV файлов для сортировки")
        return
    
    logger.info(f"Начало сортировки {len(csv_files)} файлов...")
    
    for csv_file in csv_files:
        try:
            # Читаем файл
            with open(csv_file, 'r', encoding=CSV_ENCODING) as f:
                reader = csv.reader(f, delimiter=CSV_DELIMITER)
                header = next(reader, None)
                if not header:
                    continue
                
                rows = list(reader)
            
            if not rows:
                logger.info(f"  {csv_file.name}: пустой файл, сортировка не требуется")
                continue
            
            # Определяем индексы колонок для сортировки
            # GUID: сначала ищем обычный, потом _ВладелецGUID
            if "GUID" in header:
                guid_idx = header.index("GUID")
            elif "_ВладелецGUID" in header:
                guid_idx = header.index("_ВладелецGUID")
            else:
                guid_idx = -1
            
            # Наименование: сначала ищем обычное, потом _ВладелецНаименование
            if "Наименование" in header:
                name_idx = header.index("Наименование")
            elif "_ВладелецНаименование" in header:
                name_idx = header.index("_ВладелецНаименование")
            else:
                name_idx = -1
            
            # Код: сначала ищем обычный, потом _ВладелецКод
            if "Код" in header:
                code_idx = header.index("Код")
            elif "_ВладелецКод" in header:
                code_idx = header.index("_ВладелецКод")
            else:
                code_idx = -1
            
            # Формируем ключ сортировки
            def sort_key(row):
                # Расширяем row до размера header если нужно
                while len(row) < len(header):
                    row.append("")
                
                key = []
                # GUID
                if guid_idx >= 0:
                    key.append(row[guid_idx].lower() if row[guid_idx] else "")
                # Наименование
                if name_idx >= 0:
                    key.append(row[name_idx].lower() if row[name_idx] else "")
                # Код
                if code_idx >= 0:
                    key.append(row[code_idx].lower() if row[code_idx] else "")
                
                return tuple(key) if key else ("",)
            
            # Сортируем
            sorted_rows = sorted(rows, key=sort_key)
            
            # Перезаписываем файл
            with open(csv_file, 'w', encoding=CSV_ENCODING, newline='') as f:
                writer = csv.writer(f, delimiter=CSV_DELIMITER, quoting=csv.QUOTE_MINIMAL)
                writer.writerow(header)
                writer.writerows(sorted_rows)
            
            # Формируем описание сортировки
            sort_cols = []
            if guid_idx >= 0:
                sort_cols.append("GUID")
            if name_idx >= 0:
                sort_cols.append(header[name_idx])
            if code_idx >= 0:
                sort_cols.append(header[code_idx])
            
            sort_desc = ", ".join(sort_cols) if sort_cols else "без сортировки"
            logger.info(f"  {csv_file.name}: отсортировано ({len(rows)} строк) по [{sort_desc}]")
                
        except Exception as e:
            logger.error(f"Ошибка сортировки файла {csv_file.name}: {e}")
    
    logger.info("Сортировка файлов завершена")


def clear_output_directory(output_dir: str, logger: logging.Logger) -> None:
    """Очищает директорию вывода."""
    output_path = Path(output_dir)
    if output_path.exists():
        for item in output_path.iterdir():
            if item.is_file():
                item.unlink()
                logger.info(f"Удалён файл: {item.name}")
        logger.info("Папка output очищена")
    else:
        output_path.mkdir(parents=True, exist_ok=True)
        logger.info("Папка output создана")


def setup_logging(logs_dir: str, xml_filename: str) -> logging.Logger:
    """Настраивает логирование."""
    logs_path = Path(logs_dir)
    logs_path.mkdir(parents=True, exist_ok=True)
    
    # Имя лог-файла включает имя XML и timestamp
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    log_filename = f"{Path(xml_filename).stem}_{timestamp}.log"
    log_path = logs_path / log_filename
    
    # Создаём логгер
    logger = logging.getLogger("xml_parser")
    logger.setLevel(logging.INFO)
    
    # Очищаем существующие хендлеры (для повторных запусков)
    logger.handlers.clear()
    
    # Формат логов
    formatter = logging.Formatter(
        '%(asctime)s | %(levelname)s | %(message)s',
        datefmt='%Y-%m-%d %H:%M:%S'
    )
    
    # Хендлер для файла
    file_handler = logging.FileHandler(log_path, encoding='utf-8')
    file_handler.setFormatter(formatter)
    logger.addHandler(file_handler)
    
    # Хендлер для консоли
    console_handler = logging.StreamHandler(sys.stdout)
    console_handler.setFormatter(formatter)
    logger.addHandler(console_handler)
    
    return logger


def main():
    """Точка входа."""
    parser = argparse.ArgumentParser(
        description='Парсер XML файлов 1С (Конвертация данных 2.0) в CSV'
    )
    parser.add_argument(
        'xml_file',
        help='Путь к XML файлу для парсинга'
    )
    parser.add_argument(
        '--start-line',
        type=int,
        default=0,
        help='Номер строки XML, с которой начать обработку (для продолжения после падения)'
    )
    parser.add_argument(
        '--clear-output',
        action='store_true',
        help='Очистить папку output перед запуском (по умолчанию: дозапись в существующие файлы)'
    )
    
    args = parser.parse_args()
    
    # Проверяем существование файла
    xml_path = Path(args.xml_file)
    if not xml_path.exists():
        print(f"Ошибка: файл не найден: {xml_path}")
        sys.exit(1)
    
    # Определяем директории относительно XML файла
    base_dir = xml_path.parent
    # Подпапка output с именем XML файла (без расширения)
    output_dir = base_dir / OUTPUT_DIR / xml_path.stem
    logs_dir = base_dir / LOGS_DIR
    
    # Настраиваем логирование
    logger = setup_logging(str(logs_dir), xml_path.name)
    
    # Засекаем время начала
    start_time = time.time()
    
    logger.info("=" * 60)
    logger.info("Запуск парсера XML 1С -> CSV")
    logger.info(f"XML файл: {xml_path}")
    logger.info(f"Директория вывода: {output_dir}")
    logger.info(f"Директория логов: {logs_dir}")
    logger.info(f"Стартовая строка: {args.start_line}")
    logger.info(f"Очистка output: {'Да' if args.clear_output else 'Нет (дозапись)'}")
    logger.info("=" * 60)
    
    # Очищаем папку output если указан флаг
    if args.clear_output:
        clear_output_directory(str(output_dir), logger)
    
    # Создаём менеджер CSV
    csv_manager = CSVManager(str(output_dir))
    
    try:
        # Создаём парсер и запускаем
        xml_parser = XMLParser(str(xml_path), csv_manager, logger)
        xml_parser.parse(start_line=args.start_line)
        
        # Закрываем файлы перед постобработкой
        csv_manager.close_all()
        
        # Удаляем пустые строки из CSV файлов
        logger.info("=" * 60)
        remove_empty_rows_from_csv_files(str(output_dir), logger)
        
        # Удаляем дубликаты из CSV файлов
        logger.info("=" * 60)
        remove_duplicates_from_csv_files(str(output_dir), logger)
        
        # Сортируем строки в CSV файлах
        logger.info("=" * 60)
        sort_csv_files(str(output_dir), logger)
        
        # Вычисляем время выполнения
        elapsed_time = time.time() - start_time
        elapsed_str = f"{elapsed_time:.2f} сек"
        if elapsed_time >= 60:
            minutes = int(elapsed_time // 60)
            seconds = elapsed_time % 60
            elapsed_str = f"{minutes} мин {seconds:.2f} сек"
        
        logger.info("=" * 60)
        logger.info(f"Парсинг успешно завершён! Время выполнения: {elapsed_str}")
        
        # Выводим итоговую информацию в консоль
        print()
        print("=" * 60)
        print(f"ИТОГО: Обработано объектов: {xml_parser.objects_processed}, "
              f"строк табличных частей: {xml_parser.tabular_rows_processed}")
        print(f"Время выполнения: {elapsed_str}")
        print("=" * 60)
        
    except KeyboardInterrupt:
        logger.warning("Парсинг прерван пользователем (Ctrl+C)")
        logger.info(f"Последняя обработанная строка: {xml_parser.current_line}")
        logger.info(f"Для продолжения используйте: --start-line {xml_parser.current_line}")
        print()
        print(f"Для продолжения используйте: python {sys.argv[0]} {args.xml_file} --start-line {xml_parser.current_line}")
        
    except Exception as e:
        logger.exception(f"Критическая ошибка: {e}")
        if 'xml_parser' in locals():
            logger.info(f"Последняя обработанная строка: {xml_parser.current_line}")
        sys.exit(1)
        
    finally:
        csv_manager.close_all()


if __name__ == "__main__":
    main()
