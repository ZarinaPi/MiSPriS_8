#API подсистемы конфигурирования автомобилей и оформления заказов
import json
import re
import uuid
from datetime import date
from decimal import Decimal, InvalidOperation

from flask import Blueprint, jsonify, request
from sqlalchemy.exc import IntegrityError

from .database import db
from .models.product import Product
from .models.product_classifier import ProductClassifier
from .models.unit import Unit
from .models.bom_position import BOMPosition
from .models.order_configuration import (
    Organization, ProductConfigurationRole, Enumeration, EnumerationValue,
    ConfigurationParameter, TemplateParameter, VariantParameterValue,
    ConstraintFunction, ConstraintFunctionArgument, FunctionCall,
    FunctionActualArgument, ProductConstraint, CustomerOrder, OrderPosition,
)
from .services.classifier_client import ClassifierError, validate_classifier_class_id
from .services.configuration_engine import (
    ConfigurationError, validate_expression, infer_expression_type, check_variant,
)
from .services.technology_calculations import (
    CALCULATE_TM_COST, FIND_TM, SUM_MR, TR_TO,
)

orders_config_bp = Blueprint("orders_config", __name__)


def _fail(message, status=400):
    db.session.rollback()
    return jsonify({"error": message}), status


def _data():
    value = request.get_json(silent=True)
    if not isinstance(value, dict):
        raise ValueError("Ожидается JSON-объект")
    return value


def _required_text(data, key, max_len=200):
    value = str(data.get(key, "")).strip()
    if not value:
        raise ValueError(f"Поле {key} обязательно")
    if len(value) > max_len:
        raise ValueError(f"Поле {key}: длина не должна превышать {max_len}")
    return value


def _positive_id(value, field):
    if isinstance(value, bool):
        raise ValueError(f"{field} должен быть положительным целым числом")
    try:
        result = int(value)
        if Decimal(str(value)) != Decimal(result):
            raise ValueError()
    except (TypeError, ValueError, InvalidOperation):
        raise ValueError(f"{field} должен быть положительным целым числом")
    if result <= 0:
        raise ValueError(f"{field} должен быть положительным целым числом")
    return result


def _decimal(value, field, allow_zero=True):
    try:
        result = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        raise ValueError(f"{field} должно быть числом")
    if not result.is_finite() or (result < 0 if allow_zero else result <= 0):
        raise ValueError(f"{field} имеет недопустимое значение")
    return result


def _parse_date(value, field, required=False):
    if not value:
        if required:
            raise ValueError(f"Поле {field} обязательно (формат YYYY-MM-DD)")
        return None
    try:
        return date.fromisoformat(str(value))
    except ValueError:
        raise ValueError(f"Поле {field} должно иметь формат YYYY-MM-DD")


def _role(product_id):
    row = ProductConfigurationRole.query.filter_by(product_id=product_id).first()
    return row.role if row else "WITHOUT_CONFIGURATOR"


def _get_template(template_id):
    product = db.session.get(Product, template_id)
    if not product:
        raise LookupError("Изделие-шаблон не найдено")
    role = ProductConfigurationRole.query.filter_by(product_id=template_id).first()
    if not role or role.role != "CONFIGURABLE_TEMPLATE":
        raise ValueError("Изделие не зарегистрировано как типовой шаблон с конфигуратором")
    return product


def _store_parameter_value(variant_id, parameter, raw):
    row = VariantParameterValue.query.filter_by(
        variant_product_id=variant_id, parameter_id=parameter.id_parameter
    ).first()
    if row is None:
        row = VariantParameterValue(variant_product_id=variant_id,
                                    parameter_id=parameter.id_parameter)
        db.session.add(row)
    row.value_integer = row.value_real = row.value_string = row.value_boolean = row.enum_value_id = None

    if parameter.data_type == "INTEGER":
        if isinstance(raw, bool):
            raise ValueError(f"{parameter.name}: ожидается целое число")
        try: val = int(raw)
        except (TypeError, ValueError): raise ValueError(f"{parameter.name}: ожидается целое число")
        if str(val) != str(raw).strip() and not isinstance(raw, int):
            try:
                if Decimal(str(raw)) != Decimal(val): raise ValueError()
            except Exception: raise ValueError(f"{parameter.name}: ожидается целое число")
        row.value_integer = val
    elif parameter.data_type == "REAL":
        row.value_real = _decimal(raw, parameter.name, allow_zero=True)
    elif parameter.data_type == "STRING":
        val = str(raw).strip()
        if not val or len(val) > 500: raise ValueError(f"{parameter.name}: строка должна содержать 1–500 символов")
        row.value_string = val
    elif parameter.data_type == "BOOLEAN":
        if not isinstance(raw, bool): raise ValueError(f"{parameter.name}: ожидается true или false")
        row.value_boolean = raw
    elif parameter.data_type == "ENUM":
        if not parameter.enumeration:
            raise ValueError(f"{parameter.name}: не задан справочник перечисления")
        enum_value = EnumerationValue.query.filter(
            EnumerationValue.enumeration_id == parameter.enumeration_id,
            db.or_(EnumerationValue.code == str(raw), EnumerationValue.name == str(raw))
        ).first()
        if not enum_value:
            allowed = ", ".join(v.name for v in parameter.enumeration.values)
            raise ValueError(f"{parameter.name}: значение должно быть одним из: {allowed}")
        row.enum_value_id = enum_value.id_value
    else:
        raise ValueError(f"Неизвестный тип параметра {parameter.data_type}")


def _template_parameter_map(template_id):
    rows = TemplateParameter.query.filter_by(template_product_id=template_id, is_active=True).all()
    return {r.parameter.code: r for r in rows}


def _nonnegative_int(value, field):
    if isinstance(value, bool):
        raise ValueError(f"{field} должен быть неотрицательным целым числом")
    try:
        result = int(value)
        if Decimal(str(value)) != Decimal(result):
            raise ValueError()
    except (TypeError, ValueError, InvalidOperation):
        raise ValueError(f"{field} должен быть неотрицательным целым числом")
    if result < 0:
        raise ValueError(f"{field} должен быть неотрицательным целым числом")
    return result


def _parameter_ast_type(parameter):
    if parameter.data_type in {"INTEGER", "REAL"}:
        return "NUMBER"
    if parameter.data_type in {"STRING", "ENUM"}:
        return "STRING"
    if parameter.data_type == "BOOLEAN":
        return "BOOLEAN"
    return "ANY"


def _validate_actual_arguments(template_id, function, actuals):
    """Проверяет источники фактических аргументов и их типы."""
    if not isinstance(actuals, dict):
        raise ValueError("actual_arguments должен быть объектом")
    formal_by_name = {arg.name: arg for arg in function.arguments}
    if set(actuals) != set(formal_by_name):
        raise ValueError(
            "Фактические аргументы должны точно соответствовать формальным: "
            f"{sorted(formal_by_name)}"
        )

    template_params = _template_parameter_map(template_id)
    parameter_types = {
        code: _parameter_ast_type(row.parameter)
        for code, row in template_params.items()
    }

    for arg_name, source in actuals.items():
        if not isinstance(source, dict) or len(source) != 1:
            raise ValueError(f"Аргумент {arg_name}: укажите ровно один источник")
        source_kind, raw = next(iter(source.items()))

        if source_kind == "parameter":
            if not isinstance(raw, str) or raw not in template_params:
                raise ValueError(f"Параметр {raw} не входит в активный состав конфигурации шаблона")
            actual_type = parameter_types[raw]
        elif source_kind == "constant":
            actual_type = infer_expression_type({"const": raw}, {}, {})
        elif source_kind == "enum":
            if not isinstance(raw, str):
                raise ValueError(f"Аргумент {arg_name}: enum должен быть строкой")
            actual_type = "STRING"
        elif source_kind == "expression":
            validate_expression(raw, set(), set(template_params))
            actual_type = infer_expression_type(raw, {}, parameter_types)
        else:
            raise ValueError(
                f"Аргумент {arg_name}: допустимы parameter, constant, enum или expression"
            )

        if actual_type == "LIST":
            raise ValueError(f"Аргумент {arg_name}: список нельзя передавать в функцию")
        expected_type = formal_by_name[arg_name].data_type
        compatible = (
            expected_type == "ANY"
            or (expected_type == "NUMBER" and actual_type == "NUMBER")
            or (expected_type == "STRING" and actual_type == "STRING")
            or (expected_type == "BOOLEAN" and actual_type == "BOOLEAN")
        )
        if not compatible:
            raise ValueError(
                f"Аргумент {arg_name}: источник имеет тип {actual_type}, "
                f"а формальный аргумент ожидает {expected_type}"
            )


def _recalculate_order(order):
    order.total_cost = sum((Decimal(str(p.total_price)) for p in order.positions), Decimal("0"))


# Организации

@orders_config_bp.get("/api/orders/organizations")
def list_organizations():
    rows = Organization.query.order_by(Organization.name).all()
    return jsonify({"organizations": [x.to_dict() for x in rows]})


@orders_config_bp.post("/api/orders/organizations")
def create_organization():
    try:
        data = _data()
        org_type = str(data.get("organization_type", "CUSTOMER")).upper()
        if org_type not in {"CUSTOMER", "SUPPLIER", "BOTH"}:
            raise ValueError("organization_type: CUSTOMER, SUPPLIER или BOTH")
        inn = str(data.get("inn", "")).strip() or None
        if inn and not re.fullmatch(r"\d{10}|\d{12}", inn):
            raise ValueError("ИНН должен содержать 10 или 12 цифр")
        item = Organization(
            name=_required_text(data, "name"),
            inn=inn, address=data.get("address"), phone=data.get("phone"),
            email=data.get("email"), organization_type=org_type,
        )
        db.session.add(item); db.session.commit()
        return jsonify({"status": "created", "organization": item.to_dict()}), 201
    except ValueError as exc: return _fail(str(exc))
    except IntegrityError: return _fail("Организация с таким ИНН уже существует", 409)


#Конфигуратор: шаблоны и параметры

@orders_config_bp.get("/api/configurator/templates")
def list_templates():
    roles = ProductConfigurationRole.query.filter_by(role="CONFIGURABLE_TEMPLATE").all()
    result = []
    for role in roles:
        p = role.product
        result.append({"product_id": p.id_product, "name": p.name, "designation": p.designation,
                       "price": float(p.price) if p.price is not None else None,
                       "parameters": [x.to_dict() for x in TemplateParameter.query.filter_by(
                           template_product_id=p.id_product, is_active=True).order_by(
                           TemplateParameter.display_order).all()]})
    return jsonify({"templates": result})


@orders_config_bp.post("/api/configurator/templates/<int:template_id>/enable")
def enable_template(template_id):
    """Переводит существующее изделие BOM в роль шаблона, не меняя products."""
    try:
        product = db.session.get(Product, template_id)
        if not product: raise LookupError("Изделие не найдено")
        role = ProductConfigurationRole.query.filter_by(product_id=template_id).first()
        if role and role.role == "CONFIGURATION_VARIANT":
            raise ValueError("Вариант исполнения нельзя превратить в шаблон")
        if role is None:
            role = ProductConfigurationRole(product_id=template_id, role="CONFIGURABLE_TEMPLATE")
            db.session.add(role)
        else:
            role.role = "CONFIGURABLE_TEMPLATE"
            role.template_product_id = None
        db.session.commit()
        return jsonify({"status": "ok", "template_product_id": product.id_product,
                        "name": product.name, "role": role.role})
    except LookupError as exc: return _fail(str(exc), 404)
    except ValueError as exc: return _fail(str(exc))


@orders_config_bp.post("/api/configurator/enumerations")
def create_enumeration():
    try:
        data = _data()
        item = Enumeration(code=_required_text(data, "code", 60).upper(),
                           name=_required_text(data, "name", 120))
        db.session.add(item); db.session.commit()
        return jsonify({"status": "created", "enumeration": item.to_dict()}), 201
    except ValueError as exc: return _fail(str(exc))
    except IntegrityError: return _fail("Перечисление с таким кодом уже существует", 409)


@orders_config_bp.post("/api/configurator/enumerations/<int:enum_id>/values")
def add_enumeration_value(enum_id):
    try:
        enum = db.session.get(Enumeration, enum_id)
        if not enum: raise LookupError("Перечисление не найдено")
        data = _data()
        item = EnumerationValue(enumeration_id=enum_id,
                                code=_required_text(data, "code", 60).upper(),
                                name=_required_text(data, "name", 120),
                                sort_order=int(data.get("sort_order", 0)))
        db.session.add(item); db.session.commit()
        return jsonify({"status": "created", "value": item.to_dict()}), 201
    except LookupError as exc: return _fail(str(exc), 404)
    except (ValueError, TypeError) as exc: return _fail(str(exc))
    except IntegrityError: return _fail("Такое значение уже есть в перечислении", 409)


@orders_config_bp.post("/api/configurator/parameters")
def create_parameter():
    try:
        data = _data()
        ptype = str(data.get("data_type", "")).upper()
        if ptype not in {"INTEGER", "REAL", "STRING", "BOOLEAN", "ENUM"}:
            raise ValueError("data_type: INTEGER, REAL, STRING, BOOLEAN или ENUM")
        unit_id = data.get("unit_id")
        if unit_id is not None and not db.session.get(Unit, _positive_id(unit_id, "unit_id")):
            raise LookupError("Единица измерения не найдена")
        enum_id = data.get("enumeration_id")
        if ptype == "ENUM":
            if not enum_id or not db.session.get(Enumeration, _positive_id(enum_id, "enumeration_id")):
                raise ValueError("Для ENUM-параметра обязательно существующее enumeration_id")
        elif enum_id is not None:
            raise ValueError("enumeration_id допустим только для параметра ENUM")
        if ptype in {"INTEGER", "REAL"} and unit_id is None:
            raise ValueError("Для числового параметра необходимо указать unit_id")
        item = ConfigurationParameter(
            code=_required_text(data, "code", 60).upper(),
            name=_required_text(data, "name", 120), data_type=ptype,
            unit_id=unit_id, enumeration_id=enum_id, description=data.get("description"),
        )
        db.session.add(item); db.session.commit()
        return jsonify({"status": "created", "parameter": item.to_dict()}), 201
    except LookupError as exc: return _fail(str(exc), 404)
    except ValueError as exc: return _fail(str(exc))
    except IntegrityError: return _fail("Параметр с таким кодом уже существует", 409)


@orders_config_bp.post("/api/configurator/templates/<int:template_id>/parameters")
def add_template_parameter(template_id):
    try:
        _get_template(template_id)
        data = _data()
        parameter_id = _positive_id(data.get("parameter_id"), "parameter_id")
        parameter = db.session.get(ConfigurationParameter, parameter_id)
        if not parameter: raise LookupError("Параметр не найден")
        minimum = data.get("min_value")
        maximum = data.get("max_value")
        if parameter.data_type not in {"INTEGER", "REAL"} and (minimum is not None or maximum is not None):
            raise ValueError("min_value и max_value допустимы только для INTEGER и REAL")
        minimum = _decimal(minimum, "min_value") if minimum is not None else None
        maximum = _decimal(maximum, "max_value") if maximum is not None else None
        if minimum is not None and maximum is not None and minimum > maximum:
            raise ValueError("min_value не может быть больше max_value")
        item = TemplateParameter(
            template_product_id=template_id, parameter_id=parameter_id,
            is_required=bool(data.get("is_required", True)),
            min_value=minimum, max_value=maximum,
            display_order=_nonnegative_int(data.get("display_order", 0), "display_order"), is_active=True,
        )
        db.session.add(item); db.session.commit()
        return jsonify({"status": "created", "template_parameter": item.to_dict()}), 201
    except LookupError as exc: return _fail(str(exc), 404)
    except ValueError as exc: return _fail(str(exc))
    except IntegrityError: return _fail("Параметр уже включён в состав конфигурации шаблона", 409)


@orders_config_bp.patch("/api/configurator/templates/<int:template_id>/parameters/<int:template_parameter_id>")
def update_template_parameter(template_id, template_parameter_id):
    try:
        _get_template(template_id)
        item = db.session.get(TemplateParameter, template_parameter_id)
        if not item or item.template_product_id != template_id:
            raise LookupError("Параметр не найден в составе конфигурации этого шаблона")
        data = _data()
        if "is_required" in data:
            if not isinstance(data["is_required"], bool):
                raise ValueError("is_required должен быть true или false")
            item.is_required = data["is_required"]
        if "is_active" in data:
            if not isinstance(data["is_active"], bool):
                raise ValueError("is_active должен быть true или false")
            item.is_active = data["is_active"]
        if "display_order" in data:
            item.display_order = _nonnegative_int(data["display_order"], "display_order")
        parameter_type = item.parameter.data_type
        for field in ("min_value", "max_value"):
            if field in data:
                raw = data[field]
                if raw is not None and parameter_type not in {"INTEGER", "REAL"}:
                    raise ValueError("min_value и max_value допустимы только для INTEGER и REAL")
                setattr(item, field, _decimal(raw, field) if raw is not None else None)
        if item.min_value is not None and item.max_value is not None and item.min_value > item.max_value:
            raise ValueError("min_value не может быть больше max_value")
        db.session.commit()
        return jsonify({"status": "updated", "template_parameter": item.to_dict()})
    except LookupError as exc:
        return _fail(str(exc), 404)
    except ValueError as exc:
        return _fail(str(exc))


# Функции ограничений

@orders_config_bp.post("/api/configurator/functions")
def create_constraint_function():
    try:
        data = _data()
        args = data.get("arguments")
        if not isinstance(args, list) or not args:
            raise ValueError("Функция должна иметь список формальных arguments")
        names = set()
        for arg in args:
            if not isinstance(arg, dict): raise ValueError("Описание аргумента должно быть объектом")
            name = _required_text(arg, "name", 60)
            if name in names: raise ValueError(f"Повторяется аргумент {name}")
            names.add(name)
            if str(arg.get("data_type", "ANY")).upper() not in {"NUMBER", "STRING", "BOOLEAN", "ANY"}:
                raise ValueError("Тип аргумента: NUMBER, STRING, BOOLEAN или ANY")
        expression = data.get("expression")
        validate_expression(expression, names)
        argument_types = {
            _required_text(arg, "name", 60): str(arg.get("data_type", "ANY")).upper()
            for arg in args
        }
        result_type = infer_expression_type(expression, argument_types)
        if result_type != "BOOLEAN":
            raise ValueError("Функция ограничения должна возвращать BOOLEAN")
        item = ConstraintFunction(
            code=_required_text(data, "code", 60).upper(),
            name=_required_text(data, "name", 150),
            result_type="BOOLEAN", expression_json=json.dumps(expression, ensure_ascii=False),
        )
        db.session.add(item); db.session.flush()
        for index, arg in enumerate(args, 1):
            db.session.add(ConstraintFunctionArgument(
                function_id=item.id_function, name=arg["name"],
                data_type=str(arg.get("data_type", "ANY")).upper(),
                position=int(arg.get("position", index)),
            ))
        db.session.commit()
        return jsonify({"status": "created", "function": item.to_dict()}), 201
    except ValueError as exc: return _fail(str(exc))
    except IntegrityError: return _fail("Функция или аргументы дублируются", 409)


@orders_config_bp.get("/api/configurator/templates/<int:template_id>/constraints")
def list_template_constraints(template_id):
    try:
        _get_template(template_id)
        rows = ProductConstraint.query.filter_by(
            template_product_id=template_id
        ).order_by(ProductConstraint.id_constraint).all()
        return jsonify({"template_product_id": template_id,
                        "constraints": [row.to_dict() for row in rows]})
    except LookupError as exc:
        return _fail(str(exc), 404)
    except ValueError as exc:
        return _fail(str(exc))


@orders_config_bp.post("/api/configurator/templates/<int:template_id>/constraints")
def add_template_constraint(template_id):
    try:
        _get_template(template_id)
        data = _data()
        function = db.session.get(ConstraintFunction, _positive_id(data.get("function_id"), "function_id"))
        if not function: raise LookupError("Функция ограничений не найдена")
        actuals = data.get("actual_arguments")
        _validate_actual_arguments(template_id, function, actuals)
        call = FunctionCall(function_id=function.id_function,
                            name=_required_text(data, "call_name", 120))
        db.session.add(call); db.session.flush()
        for arg_name, source in actuals.items():
            db.session.add(FunctionActualArgument(call_id=call.id_call,
                argument_name=arg_name, source_json=json.dumps(source, ensure_ascii=False)))
        constraint = ProductConstraint(
            template_product_id=template_id, call_id=call.id_call,
            description=_required_text(data, "description", 250),
            error_message=_required_text(data, "error_message", 500),
            is_active=True,
        )
        db.session.add(constraint); db.session.commit()
        return jsonify({"status": "created", "constraint": constraint.to_dict()}), 201
    except LookupError as exc: return _fail(str(exc), 404)
    except ValueError as exc: return _fail(str(exc))
    except IntegrityError: return _fail("Такое ограничение уже добавлено", 409)


@orders_config_bp.patch("/api/configurator/templates/<int:template_id>/constraints/<int:constraint_id>")
def update_template_constraint(template_id, constraint_id):
    try:
        _get_template(template_id)
        item = db.session.get(ProductConstraint, constraint_id)
        if not item or item.template_product_id != template_id:
            raise LookupError("Ограничение не найдено у указанного шаблона")
        data = _data()
        if "description" in data:
            item.description = _required_text(data, "description", 250)
        if "error_message" in data:
            item.error_message = _required_text(data, "error_message", 500)
        if "is_active" in data:
            if not isinstance(data["is_active"], bool):
                raise ValueError("is_active должен быть true или false")
            item.is_active = data["is_active"]
        if "actual_arguments" in data:
            actuals = data["actual_arguments"]
            _validate_actual_arguments(template_id, item.call.function, actuals)
            item.call.actual_arguments.clear()
            for arg_name, source in actuals.items():
                db.session.add(FunctionActualArgument(
                    call_id=item.call_id,
                    argument_name=arg_name,
                    source_json=json.dumps(source, ensure_ascii=False),
                ))
        db.session.commit()
        return jsonify({"status": "updated", "constraint": item.to_dict()})
    except LookupError as exc:
        return _fail(str(exc), 404)
    except ValueError as exc:
        return _fail(str(exc))
    except IntegrityError:
        return _fail("Не удалось обновить фактические аргументы ограничения", 409)


# Создание и проверка вариантов исполнения
@orders_config_bp.post("/api/configurator/templates/<int:template_id>/variants")
def create_variant(template_id):
    try:
        # ЛР4: не обходим проверку совместимости через старый API.
        from .models.assembly import AssemblyTemplate
        if db.session.get(AssemblyTemplate, template_id):
            return _fail(f"Шаблон ЛР4: используйте /api/lr4/templates/{template_id}/drafts", 409)
        template = _get_template(template_id)
        data = _data()
        values = data.get("values")
        if not isinstance(values, dict):
            raise ValueError("values должен быть объектом вида {КОД_ПАРАМЕТРА: значение}")
        params = _template_parameter_map(template_id)
        unknown = set(values) - set(params)
        if unknown: raise ValueError(f"Параметры не входят в состав шаблона: {sorted(unknown)}")
        missing = [code for code, tp in params.items() if tp.is_required and code not in values]
        if missing: raise ValueError(f"Не заданы обязательные параметры: {', '.join(missing)}")

        designation = f"VAR-{template_id}-{uuid.uuid4().hex[:8].upper()}"
        variant = Product(
            name=(str(data.get("name") or f"{template.name} — вариант").strip())[:150],
            designation=designation, product_type=template.product_type,
            classifier_id=template.classifier_id,
            classifier_class_id=validate_classifier_class_id(
                data.get("classifier_class_id", template.classifier_class_id)
            ),
            base_product_id=template.id_product,
            price=template.price,
        )
        db.session.add(variant); db.session.flush()
        db.session.add(ProductConfigurationRole(
            product_id=variant.id_product, role="CONFIGURATION_VARIANT",
            template_product_id=template_id,
        ))

        # Вариант получает собственные строки базового BOM шаблона.
        # Копируются только позиции is_base=True; исходные модификации 10/11
        # и необязательные компоненты не затрагиваются.
        base_positions = BOMPosition.query.filter_by(
            parent_product_id=template.id_product, is_base=True
        ).all()
        for position in base_positions:
            db.session.add(BOMPosition(
                parent_product_id=variant.id_product,
                component_product_id=position.component_product_id,
                consumption=position.consumption,
                for_quantity=position.for_quantity,
                is_base=True,
                unit_id=position.unit_id,
            ))

        for code, raw in values.items():
            _store_parameter_value(variant.id_product, params[code].parameter, raw)
        db.session.flush()
        result = check_variant(variant.id_product)
        if not result["valid"]:
            db.session.rollback()
            return jsonify({"valid": False, "errors": result["errors"],
                            "message": "Вариант не сохранён: нарушены ограничения"}), 422
        db.session.commit()
        return jsonify({"status": "created", "valid": True,
                        "variant": {"id_product": variant.id_product,
                                    "name": variant.name, "designation": variant.designation,
                                    "template_product_id": template_id,
                                    "classifier_class_id": variant.classifier_class_id,
                                    "configuration": result}}), 201
    except ClassifierError as exc: return _fail(str(exc), exc.status)
    except LookupError as exc: return _fail(str(exc), 404)
    except (ValueError, ConfigurationError) as exc: return _fail(str(exc))
    except IntegrityError: return _fail("Не удалось создать вариант исполнения", 409)


@orders_config_bp.get("/api/configurator/variants/<int:variant_id>/check")
def check_variant_route(variant_id):
    try:
        result = check_variant(variant_id)
        return jsonify(result), 200 if result["valid"] else 422
    except ConfigurationError as exc: return _fail(str(exc))


@orders_config_bp.get("/api/configurator/templates/<int:template_id>/bom")
def template_bom(template_id):
    """Возвращает базовый BOM текущего шаблона. Опциональные BOM-правила
    намеренно не генерируются автоматически: все существующие позиции имеют is_base=1."""
    try:
        _get_template(template_id)
        rows = BOMPosition.query.filter_by(parent_product_id=template_id).all()
        return jsonify({"template_product_id": template_id,
                        "components": [{
                            "component_product_id": r.component_product_id,
                            "name": r.component_product.name,
                            "designation": r.component_product.designation,
                            "consumption": float(r.consumption),
                            "for_quantity": float(r.for_quantity),
                            "is_base": bool(r.is_base),
                            "unit": r.unit.short_name,
                        } for r in rows]})
    except LookupError as exc: return _fail(str(exc), 404)
    except ValueError as exc: return _fail(str(exc))


# Заказы+
@orders_config_bp.post("/api/orders")
def create_order():
    try:
        data = _data()
        customer_id = _positive_id(data.get("customer_id"), "customer_id")
        supplier_id = _positive_id(data.get("supplier_id"), "supplier_id")
        customer = db.session.get(Organization, customer_id)
        supplier = db.session.get(Organization, supplier_id)
        if not customer or customer.organization_type not in {"CUSTOMER", "BOTH"}:
            raise ValueError("Заказчик не найден или не имеет типа CUSTOMER")
        if not supplier or supplier.organization_type not in {"SUPPLIER", "BOTH"}:
            raise ValueError("Поставщик не найден или не имеет типа SUPPLIER")
        order_date = _parse_date(data.get("order_date"), "order_date") or date.today()
        delivery = _parse_date(data.get("planned_delivery_date"), "planned_delivery_date")
        if delivery and delivery < order_date:
            raise ValueError("Срок поставки не может быть раньше даты заказа")
        number = str(data.get("order_number") or f"CAR-{date.today():%Y%m%d}-{uuid.uuid4().hex[:6].upper()}")
        item = CustomerOrder(
            order_number=number, order_date=order_date,
            customer_id=customer_id, supplier_id=supplier_id,
            contact_person=_required_text(data, "contact_person", 120),
            contact_phone=data.get("contact_phone"), contact_email=data.get("contact_email"),
            planned_delivery_date=delivery, delivery_address=data.get("delivery_address"),
            comment=data.get("comment"), status="DRAFT", total_cost=0,
        )
        db.session.add(item); db.session.commit()
        return jsonify({"status": "created", "order": item.to_dict()}), 201
    except LookupError as exc: return _fail(str(exc), 404)
    except ValueError as exc: return _fail(str(exc))
    except IntegrityError: return _fail("Номер заказа уже используется", 409)


@orders_config_bp.get("/api/orders/<int:order_id>")
def get_order(order_id):
    item = db.session.get(CustomerOrder, order_id)
    if not item: return _fail("Заказ не найден", 404)
    return jsonify(item.to_dict())




@orders_config_bp.get("/api/orders/positions/<int:position_id>/technology-evaluation")
def evaluate_order_position_technology(position_id):
    try:
        position = db.session.get(OrderPosition, position_id)
        if not position:
            raise LookupError("Позиция заказа не найдена")
        from .models.assembly import AssemblySnapshot
        from .services.assembly_engine import documents

        product = db.session.get(Product, position.product_id)
        snapshot = db.session.get(AssemblySnapshot, position.product_id)
        role = ProductConfigurationRole.query.filter_by(
            product_id=position.product_id
        ).first()
        # Prefer an explicit route on the ordered product, then its linked ancestors.
        candidate = product.id_product
        seen = set()
        route = FIND_TM(candidate)
        while not route["positions"]:
            seen.add(candidate)
            current = db.session.get(Product, candidate)
            parent = (role.template_product_id if candidate == product.id_product
                      and role and role.role == "CONFIGURATION_VARIANT"
                      else current.base_product_id)
            if not parent or parent in seen:
                break
            candidate = parent
            route = FIND_TM(candidate)
        has_route = bool(route["positions"])
        inherited = has_route and candidate != product.id_product
        quantity = position.quantity
        labor = TR_TO(candidate, quantity)
        cost = CALCULATE_TM_COST(candidate, quantity)
        materials = SUM_MR(candidate, quantity)
        notes = []
        if snapshot is not None:
            rows = documents(snapshot.tree, quantity)
            materials = dict(product_id=product.id_product, product_name=product.name,
                             requested_quantity=str(quantity), materials=rows)
            details, missing = [], []
            material_cost = Decimal(0)
            for row in rows:
                component = db.session.get(Product, row["product_id"])
                price = component.price if component else None
                if price is None:
                    missing.append(dict(product_id=row["product_id"], product_name=row["name"],
                                        quantity=row["quantity"]))
                    continue
                amount = Decimal(row["quantity"]) * Decimal(str(price))
                material_cost += amount
                details.append(dict(product_id=row["product_id"], product_name=row["name"],
                                    quantity=row["quantity"], unit_price=str(price), cost=str(amount)))
            cost.update(product_id=product.id_product, product_name=product.name,
                        material_cost=str(material_cost), material_details=details,
                        unpriced_materials=missing)
            notes.append("Материалы рассчитаны по сохранённой комплектации и текущим ценам справочника.")
        elif inherited:
            notes.append("Материалы рассчитаны по связанному базовому маршруту.")
        if inherited:
            notes.append("Трудоёмкость оценена по связанному базовому маршруту; отдельные операции выбранных компонентов не учтены.")
        if not has_route:
            notes.append("Технологический маршрут не задан. Трудоёмкость и полная себестоимость не определены.")
            labor["total_labor_time"] = None
            cost["labor_cost"] = None
        complete = has_route and not cost["unpriced_materials"] and not cost["unpriced_labor"]
        # An inherited route is an estimate, not a verified route for the configuration.
        cost["calculation_complete"] = bool(complete and not inherited)
        cost["total_cost"] = (str(Decimal(cost["material_cost"]) + Decimal(cost["labor_cost"]))
                              if complete else None)
        if not notes:
            notes.append("Расчёт выполнен по технологическому маршруту изделия.")
        return jsonify({
            "order_position_id": position_id,
            "ordered_product_id": position.product_id,
            "technology_product_id": candidate if has_route else None,
            "quantity": quantity,
            "route": route,
            "material_requirements": materials,
            "labor_requirements": labor,
            "technology_cost": cost,
            "note": " ".join(notes),
        })
    except LookupError as exc:
        return _fail(str(exc), 404)
    except (ValueError, ZeroDivisionError) as exc:
        return _fail(f"Не удалось выполнить технологическую оценку: {exc}", 422)


@orders_config_bp.post("/api/orders/<int:order_id>/positions")
def add_order_position(order_id):
    try:
        order = db.session.get(CustomerOrder, order_id)
        if not order: raise LookupError("Заказ не найден")
        if order.status != "DRAFT": raise ValueError("Изменять можно только заказ в статусе DRAFT")
        data = _data()
        product_id = _positive_id(data.get("product_id"), "product_id")
        product = db.session.get(Product, product_id)
        if not product: raise LookupError("Изделие не найдено")
        role = _role(product_id)
        if role == "CONFIGURABLE_TEMPLATE":
            raise ValueError("Нельзя добавить шаблон напрямую. Сначала создайте вариант исполнения")
        if role == "CONFIGURATION_VARIANT":
            result = check_variant(product_id)
            if not result["valid"]:
                raise ValueError("Вариант исполнения не прошёл проверку ограничений")
        quantity = _positive_id(data.get("quantity"), "quantity")
        price = _decimal(data.get("unit_price", product.price or 0), "unit_price")
        position = OrderPosition(
            order_id=order_id, product_id=product_id, quantity=quantity,
            unit_price=price, total_price=price * quantity,
            comment=data.get("comment"), status="DRAFT",
        )
        db.session.add(position); db.session.flush()
        _recalculate_order(order)
        db.session.commit()
        return jsonify({"status": "created", "position": position.to_dict(),
                        "order_total": float(order.total_cost)}), 201
    except LookupError as exc: return _fail(str(exc), 404)
    except (ValueError, ConfigurationError) as exc: return _fail(str(exc))
    except IntegrityError: return _fail("Не удалось добавить позицию", 409)


@orders_config_bp.patch("/api/orders/positions/<int:position_id>")
def update_order_position(position_id):
    try:
        position = db.session.get(OrderPosition, position_id)
        if not position: raise LookupError("Позиция заказа не найдена")
        if position.order.status != "DRAFT": raise ValueError("Изменять можно только позицию черновика")
        data = _data()
        if "quantity" in data:
            position.quantity = _positive_id(data["quantity"], "quantity")
        if "comment" in data: position.comment = data["comment"]
        if "unit_price" in data: position.unit_price = _decimal(data["unit_price"], "unit_price")
        position.total_price = Decimal(str(position.unit_price)) * position.quantity
        _recalculate_order(position.order)
        db.session.commit()
        return jsonify({"position": position.to_dict(), "order_total": float(position.order.total_cost)})
    except LookupError as exc: return _fail(str(exc), 404)
    except ValueError as exc: return _fail(str(exc))


@orders_config_bp.delete("/api/orders/positions/<int:position_id>")
def delete_order_position(position_id):
    position = db.session.get(OrderPosition, position_id)
    if not position: return _fail("Позиция заказа не найдена", 404)
    if position.order.status != "DRAFT": return _fail("Удалять можно только позиции черновика", 409)
    order = position.order
    db.session.delete(position); db.session.flush()
    _recalculate_order(order); db.session.commit()
    return jsonify({"status": "deleted", "order_total": float(order.total_cost)})


@orders_config_bp.post("/api/orders/<int:order_id>/submit")
def submit_order(order_id):
    order = db.session.get(CustomerOrder, order_id)
    if not order: return _fail("Заказ не найден", 404)
    if order.status != "DRAFT": return _fail("На согласование можно передать только черновик", 409)
    if not order.positions: return _fail("Нельзя отправить заказ без позиций")
    order.status = "SUBMITTED"
    for position in order.positions: position.status = "IN_REVIEW"
    db.session.commit()
    return jsonify({"status": "submitted", "order": order.to_dict()})


@orders_config_bp.post("/api/orders/<int:order_id>/reopen")
def reopen_order(order_id):
    order = db.session.get(CustomerOrder, order_id)
    if not order:
        return _fail("Заказ не найден", 404)
    if order.status != "REJECTED":
        return _fail("На доработку можно вернуть только отклонённый заказ", 409)
    # Preserve rejection history even if the manager later removes a position.
    reasons = list(dict.fromkeys(p.comment.strip() for p in order.positions if p.comment and p.comment.strip()))
    if reasons:
        entry = "Причина предыдущего отклонения: " + "; ".join(reasons)
        order.comment = ((order.comment or "") + "\n" + entry).strip()
    order.status = "DRAFT"
    for position in order.positions:
        position.status = "DRAFT"
    db.session.commit()
    return jsonify({"status": "reopened", "order": order.to_dict()})


@orders_config_bp.post("/api/orders/<int:order_id>/decision")
def decide_order(order_id):
    try:
        order = db.session.get(CustomerOrder, order_id)
        if not order: raise LookupError("Заказ не найден")
        if order.status != "SUBMITTED": raise ValueError("Решение возможно только для SUBMITTED")
        data = _data()
        decision = str(data.get("decision", "")).lower()
        if decision not in {"approve", "reject"}: raise ValueError("decision: approve или reject")
        order.status = "APPROVED" if decision == "approve" else "REJECTED"
        for position in order.positions:
            position.status = "APPROVED" if decision == "approve" else "REJECTED"
        if decision == "reject" and not data.get("reason"):
            raise ValueError("При отклонении необходимо указать reason")
        if decision == "reject":
            for position in order.positions: position.comment = str(data["reason"])
        db.session.commit()
        return jsonify({"order": order.to_dict()})
    except LookupError as exc: return _fail(str(exc), 404)
    except ValueError as exc: return _fail(str(exc))

# Read-only collections for the coursework UI.
@orders_config_bp.get("/api/orders")
def list_orders():
    return jsonify(orders=[item.to_dict() for item in CustomerOrder.query.order_by(CustomerOrder.id_order.desc()).all()])


@orders_config_bp.get("/api/configurator/functions")
def list_constraint_functions():
    return jsonify(functions=[item.to_dict() for item in ConstraintFunction.query.order_by(ConstraintFunction.id_function).all()])
