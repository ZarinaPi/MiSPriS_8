"""Идемпотентное заполнение конфигуратора для существующей БД BOM.

Запуск из каталога, содержащего пакет bom:
    python -m bom.seed_order_configuration
Шаблон: существующее изделие products.id_product = 8 («Автомобиль Стандарт»).
Числовые диапазоны и правила ниже — учебные ограничения, а не паспортные
характеристики конкретной марки автомобиля.
"""
import json
from bom.app import app
from bom.database import db
from bom.models.product import Product
from bom.models.unit import Unit
from bom.models.order_configuration import (
    ProductConfigurationRole, Enumeration, EnumerationValue,
    ConfigurationParameter, TemplateParameter, ConstraintFunction,
    ConstraintFunctionArgument, FunctionCall, FunctionActualArgument,
    ProductConstraint, Organization,
)

TEMPLATE_ID = 8


def get_or_create(model, defaults=None, **kwargs):
    obj = model.query.filter_by(**kwargs).first()
    if obj:
        return obj
    obj = model(**kwargs, **(defaults or {}))
    db.session.add(obj)
    db.session.flush()
    return obj


def seed():
    with app.app_context():
        db.create_all()
        template = db.session.get(Product, TEMPLATE_ID)
        if not template:
            raise RuntimeError("В БД не найден products.id_product=8 (Автомобиль Стандарт)")

        role = ProductConfigurationRole.query.filter_by(product_id=TEMPLATE_ID).first()
        if role and role.role != "CONFIGURABLE_TEMPLATE":
            raise RuntimeError("Изделие №8 уже имеет другую роль конфигуратора")
        if not role:
            db.session.add(ProductConfigurationRole(
                product_id=TEMPLATE_ID, role="CONFIGURABLE_TEMPLATE"
            ))

        # Справочники перечислений.
        enum_specs = {
            "FUEL_TYPE": ("Тип топлива", [
                ("PETROL", "Бензин"), ("DIESEL", "Дизель"),
                ("ELECTRIC", "Электричество"), ("HYBRID", "Гибрид"),
            ]),
            "TRANSMISSION_TYPE": ("Коробка передач", [
                ("MANUAL", "Механическая"), ("AUTOMATIC", "Автоматическая"),
                ("ROBOT", "Роботизированная"), ("CVT", "Вариатор"),
            ]),
            "DRIVE_TYPE": ("Тип привода", [
                ("FRONT", "Передний"), ("REAR", "Задний"), ("AWD", "Полный"),
            ]),
        }
        enums = {}
        for code, (name, values) in enum_specs.items():
            enum = get_or_create(Enumeration, code=code, defaults={"name": name})
            enums[code] = enum
            for sort, (vcode, vname) in enumerate(values, 1):
                get_or_create(EnumerationValue, enumeration_id=enum.id_enumeration,
                              code=vcode, defaults={"name": vname, "sort_order": sort})

        # Единицы берутся из существующего справочника ei.
        # Добавляется только запись-единица «л.с.», новая таблица не создаётся.
        get_or_create(Unit, short_name="л.с.", defaults={"name": "Лошадиные силы"})
        units = {u.short_name: u for u in Unit.query.all()}
        parameter_specs = [
            ("FUEL", "Тип топлива", "ENUM", None, "FUEL_TYPE", "Тип силовой установки"),
            ("ENGINE_VOLUME", "Рабочий объём двигателя", "REAL", "л", None, "Для электромобиля — 0"),
            ("ENGINE_POWER", "Мощность двигателя", "INTEGER", "л.с.", None, "Мощность в лошадиных силах"),
            ("TRANSMISSION", "Коробка передач", "ENUM", None, "TRANSMISSION_TYPE", None),
            ("DRIVE", "Тип привода", "ENUM", None, "DRIVE_TYPE", None),
            ("DOORS", "Количество дверей", "INTEGER", "шт", None, None),
            ("SEATS", "Количество пассажирских мест", "INTEGER", "шт", None, None),
            ("FUEL_CONSUMPTION", "Расход топлива", "REAL", "л/100км", None, "Для электромобиля задаётся 0"),
        ]
        params = {}
        for code, name, ptype, unit_code, enum_code, description in parameter_specs:
            unit = units.get(unit_code) if unit_code else None
            if unit_code and not unit:
                raise RuntimeError(f"В ei отсутствует единица измерения {unit_code}")
            enum = enums.get(enum_code) if enum_code else None
            params[code] = get_or_create(
                ConfigurationParameter, code=code,
                defaults={"name": name, "data_type": ptype,
                          "unit_id": unit.id_ei if unit else None,
                          "enumeration_id": enum.id_enumeration if enum else None,
                          "description": description}
            )
            # Поддерживаем актуальные метаданные и при повторном запуске seed.
            params[code].name = name
            params[code].data_type = ptype
            params[code].unit_id = unit.id_ei if unit else None
            params[code].enumeration_id = enum.id_enumeration if enum else None
            params[code].description = description

        # Состав параметров конфигурации и простые индивидуальные границы.
        bounds = {
            "ENGINE_VOLUME": (0, 5),
            "ENGINE_POWER": (50, 500),
            "DOORS": (2, 5),
            "SEATS": (2, 9),
            "FUEL_CONSUMPTION": (0, 25),
        }
        for order, code in enumerate(params, 1):
            minimum, maximum = bounds.get(code, (None, None))
            template_parameter = get_or_create(
                TemplateParameter, template_product_id=TEMPLATE_ID,
                parameter_id=params[code].id_parameter,
                defaults={"is_required": True, "min_value": minimum,
                          "max_value": maximum, "display_order": order, "is_active": True}
            )
            template_parameter.is_required = True
            template_parameter.min_value = minimum
            template_parameter.max_value = maximum
            template_parameter.display_order = order
            template_parameter.is_active = True

        # Универсальные функции: выражение хранится как JSON AST, не как исполняемый Python.
        function_specs = [
            ("RANGE", "Проверка диапазона", ["value", "minimum", "maximum"],
             {"op": "and", "args": [
                 {"op": "ge", "args": [{"arg": "value"}, {"arg": "minimum"}]},
                 {"op": "le", "args": [{"arg": "value"}, {"arg": "maximum"}]},
             ]}),
            ("IMPLIES", "Условное ограничение", ["condition", "consequence"],
             {"op": "implies", "args": [{"arg": "condition"}, {"arg": "consequence"}]}),
            ("LE", "Проверка верхней границы", ["left", "right"],
             {"op": "le", "args": [{"arg": "left"}, {"arg": "right"}]}),
            ("GT", "Проверка строгого превышения", ["left", "right"],
             {"op": "gt", "args": [{"arg": "left"}, {"arg": "right"}]}),
            ("GE", "Проверка нижней границы", ["left", "right"],
             {"op": "ge", "args": [{"arg": "left"}, {"arg": "right"}]}),
            ("EQ", "Проверка равенства", ["left", "right"],
             {"op": "eq", "args": [{"arg": "left"}, {"arg": "right"}]}),
            ("NE", "Проверка неравенства", ["left", "right"],
             {"op": "ne", "args": [{"arg": "left"}, {"arg": "right"}]}),
        ]
        function_argument_types = {
            "RANGE": {"value": "NUMBER", "minimum": "NUMBER", "maximum": "NUMBER"},
            "IMPLIES": {"condition": "BOOLEAN", "consequence": "BOOLEAN"},
            "LE": {"left": "ANY", "right": "ANY"},
            "GT": {"left": "ANY", "right": "ANY"},
            "GE": {"left": "ANY", "right": "ANY"},
            "EQ": {"left": "ANY", "right": "ANY"},
            "NE": {"left": "ANY", "right": "ANY"},
        }
        functions = {}
        for code, name, arg_names, expression in function_specs:
            fn = get_or_create(ConstraintFunction, code=code, defaults={
                "name": name, "result_type": "BOOLEAN",
                "expression_json": json.dumps(expression, ensure_ascii=False),
            })
            functions[code] = fn
            fn.name = name
            fn.result_type = "BOOLEAN"
            fn.expression_json = json.dumps(expression, ensure_ascii=False)
            for pos, arg_name in enumerate(arg_names, 1):
                argument = get_or_create(
                    ConstraintFunctionArgument, function_id=fn.id_function,
                    name=arg_name,
                    defaults={"data_type": function_argument_types[code][arg_name], "position": pos}
                )
                # get_or_create не обновляет defaults у уже существующих записей.
                argument.data_type = function_argument_types[code][arg_name]
                argument.position = pos

        # Вызовы функций и ограничения конкретного шаблона.
        def add_constraint(code, call_name, description, error, actuals):
            fn = functions[code]
            call = FunctionCall.query.filter_by(function_id=fn.id_function, name=call_name).first()
            if not call:
                call = FunctionCall(function_id=fn.id_function, name=call_name)
                db.session.add(call); db.session.flush()
                for arg_name, source in actuals.items():
                    db.session.add(FunctionActualArgument(
                        call_id=call.id_call, argument_name=arg_name,
                        source_json=json.dumps(source, ensure_ascii=False),
                    ))
            if not ProductConstraint.query.filter_by(
                template_product_id=TEMPLATE_ID, call_id=call.id_call
            ).first():
                db.session.add(ProductConstraint(
                    template_product_id=TEMPLATE_ID, call_id=call.id_call,
                    description=description, error_message=error, is_active=True,
                ))

        def par(code): return {"parameter": code}
        def const(value): return {"constant": value}
        def enum(value): return {"enum": value}

        add_constraint("RANGE", "POWER_50_500", "Мощность 50–500 л. с.",
                       "Мощность двигателя должна находиться в диапазоне от 50 до 500 л. с.",
                       {"value": par("ENGINE_POWER"), "minimum": const(50), "maximum": const(500)})
        add_constraint("RANGE", "VOLUME_0_5", "Объём двигателя 0–5 л.",
                       "Объём двигателя должен находиться в диапазоне от 0 до 5 л.",
                       {"value": par("ENGINE_VOLUME"), "minimum": const(0), "maximum": const(5)})
        add_constraint("RANGE", "DOORS_2_5", "Количество дверей 2–5.",
                       "Количество дверей должно быть от 2 до 5.",
                       {"value": par("DOORS"), "minimum": const(2), "maximum": const(5)})
        add_constraint("RANGE", "SEATS_2_9", "Количество мест 2–9.",
                       "Количество мест должно быть от 2 до 9.",
                       {"value": par("SEATS"), "minimum": const(2), "maximum": const(9)})
        add_constraint("RANGE", "CONSUMPTION_0_25", "Расход топлива 0–25 л/100 км.",
                       "Расход топлива должен быть от 0 до 25 л/100 км.",
                       {"value": par("FUEL_CONSUMPTION"), "minimum": const(0), "maximum": const(25)})

        # Электрический двигатель => объём ДВС равен 0.
        add_constraint("IMPLIES", "EV_VOLUME_ZERO", "Для электромобиля объём ДВС равен 0.",
                       "Для электрической силовой установки объём двигателя внутреннего сгорания должен быть равен 0.",
                       {"condition": {"expression": {"op": "eq", "args": [{"parameter": "FUEL"}, {"const": "Электричество"}]}},
                        "consequence": {"expression": {"op": "eq", "args": [{"parameter": "ENGINE_VOLUME"}, {"const": 0}]}}})
        # Неэлектрический автомобиль => объём ДВС больше 0.
        add_constraint("IMPLIES", "ICE_VOLUME_POSITIVE", "Для ДВС объём больше 0.",
                       "Для бензиновой, дизельной или гибридной модели объём двигателя должен быть больше 0.",
                       {"condition": {"expression": {"op": "ne", "args": [{"parameter": "FUEL"}, {"const": "Электричество"}]}},
                        "consequence": {"expression": {"op": "gt", "args": [{"parameter": "ENGINE_VOLUME"}, {"const": 0}]}}})
        # Полный привод требует мощности не менее 120 л. с.
        add_constraint("IMPLIES", "AWD_POWER_120", "Полный привод требует мощность не менее 120 л. с.",
                       "Для полного привода мощность должна быть не менее 120 л. с.",
                       {"condition": {"expression": {"op": "eq", "args": [{"parameter": "DRIVE"}, {"const": "Полный"}]}},
                        "consequence": {"expression": {"op": "ge", "args": [{"parameter": "ENGINE_POWER"}, {"const": 120}]}}})
        # Учебное, не универсальное автомобильное правило.
        add_constraint("IMPLIES", "DIESEL_NOT_CVT", "Дизельная модель не использует вариатор.",
                       "В учебной модели для дизельного двигателя запрещена коробка передач «Вариатор».",
                       {"condition": {"expression": {"op": "eq", "args": [{"parameter": "FUEL"}, {"const": "Дизель"}]}},
                        "consequence": {"expression": {"op": "ne", "args": [{"parameter": "TRANSMISSION"}, {"const": "Вариатор"}]}}})
        # Арифметическое отношение двух параметров с одинаковой ЕИ (шт./шт.).
        add_constraint("IMPLIES", "SEATS_DOORS_RATIO", "Не более 2,5 пассажирских мест на одну дверь.",
                       "Отношение количества пассажирских мест к количеству дверей не должно превышать 2,5.",
                       {"condition": {"expression": {"op": "gt", "args": [{"parameter": "DOORS"}, {"const": 0}]}},
                        "consequence": {"expression": {"op": "le", "args": [
                            {"op": "div", "args": [{"parameter": "SEATS"}, {"parameter": "DOORS"}]}, {"const": 2.5}]}}})
        # Условное ограничение IF/THEN через implication.
        add_constraint("IMPLIES", "MANY_SEATS_FOUR_DOORS", "При количестве мест более 5 требуется не менее 4 дверей.",
                       "Если количество пассажирских мест больше 5, количество дверей должно быть не менее 4.",
                       {"condition": {"expression": {"op": "gt", "args": [{"parameter": "SEATS"}, {"const": 5}]}},
                        "consequence": {"expression": {"op": "ge", "args": [{"parameter": "DOORS"}, {"const": 4}]}}})

        # Пример организаций для демонстрации заказов (не создаём дубликаты).
        get_or_create(Organization, name="ООО «СитиКар»",
                      defaults={"organization_type": "CUSTOMER", "inn": "7800000001",
                                "phone": "+7-812-000-00-01", "email": "procurement@citycar.example"})
        get_or_create(Organization, name="ООО «АвтоПоставка»",
                      defaults={"organization_type": "SUPPLIER", "inn": "7800000002",
                                "phone": "+7-812-000-00-02", "email": "sales@autopostavka.example"})

        db.session.commit()
        print("Конфигуратор подготовлен. Шаблон: product_id=8 (Автомобиль Стандарт).")
        print("Внимание: автомобили 10 и 11 не помечены вариантами конфигуратора,")
        print("поскольку в исходной БД у них нет сохранённых значений параметров.")


if __name__ == "__main__":
    seed()
