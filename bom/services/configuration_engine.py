#ATS способ представить выражение в виде дерева, каждый узел обозначает операцию, аргумент или значение
# интерпретатор выражений для добавления новых ограничений
import json
import math
from decimal import Decimal, InvalidOperation

from ..models.order_configuration import (
    ProductConfigurationRole,
    TemplateParameter,
    VariantParameterValue,
    ProductConstraint,
    FunctionActualArgument,
)


class ConfigurationError(ValueError):
    """Ошибка структуры выражения, типов или проверки конфигурации."""

#допустимые операции
ALLOWED_OPS = {
    "add", "sub", "mul", "div", "eq", "ne", "gt", "ge", "lt", "le",
    "in", "and", "or", "not", "implies", "if",
}
#ограничения размера дерева
MAX_AST_DEPTH = 30
MAX_AST_NODES = 200

#определить тип значений
def _python_type(value):
    if isinstance(value, bool):
        return "BOOLEAN"
    if isinstance(value, (int, float, Decimal)):
        return "NUMBER"
    if isinstance(value, str):
        return "STRING"
    if isinstance(value, (list, tuple, set)):
        return "LIST"
    if value is None:
        return "NULL"
    return "ANY"

#совместимость типов
def _compatible(left, right):
    if left == right:
        return True
    return left in {"ANY", "NULL"} or right in {"ANY", "NULL"}


def validate_expression(node, allowed_args, allowed_parameters=None):
    """Проверяет AST: ключи, имена, арность операторов, глубину и размер."""
    allowed_parameters = allowed_parameters or set()
    counter = {"nodes": 0}

    def visit(current, depth):
        counter["nodes"] += 1
        if counter["nodes"] > MAX_AST_NODES:
            raise ConfigurationError(f"Выражение слишком большое: максимум {MAX_AST_NODES} узлов")
        if depth > MAX_AST_DEPTH:
            raise ConfigurationError(f"Выражение слишком глубокое: максимум {MAX_AST_DEPTH} уровней")

        if current is None or isinstance(current, (bool, int, str)):
            return
        if isinstance(current, float):
            if not math.isfinite(current):
                raise ConfigurationError("Числовая константа должна быть конечной")
            return
        if isinstance(current, list):
            if not all(x is None or isinstance(x, (bool, int, float, str)) for x in current):
                raise ConfigurationError("Список-константа может содержать только простые значения")
            if any(isinstance(x, float) and not math.isfinite(x) for x in current):
                raise ConfigurationError("Числовые элементы списка должны быть конечными")
            return
        if not isinstance(current, dict):
            raise ConfigurationError("Узел выражения должен быть объектом или константой")

        if "arg" in current:
            if set(current) != {"arg"} or not isinstance(current["arg"], str):
                raise ConfigurationError("Некорректный узел формального аргумента")
            if current["arg"] not in allowed_args:
                raise ConfigurationError(f"Неизвестный формальный аргумент: {current['arg']}")
            return

        if "parameter" in current:
            if set(current) != {"parameter"} or not isinstance(current["parameter"], str):
                raise ConfigurationError("Некорректный узел параметра")
            if current["parameter"] not in allowed_parameters:
                raise ConfigurationError(f"Неизвестный параметр в выражении: {current['parameter']}")
            return

        if "const" in current:
            if set(current) != {"const"}:
                raise ConfigurationError("Некорректная константа")
            visit(current["const"], depth + 1)
            return

        op = current.get("op")
        if op not in ALLOWED_OPS:
            raise ConfigurationError(f"Недопустимый оператор: {op}")

        if op == "if":
            if set(current) != {"op", "condition", "then", "else"} and set(current) != {"op", "condition", "then"}:
                raise ConfigurationError("Для if допустимы только op, condition, then и необязательный else")
            if "condition" not in current or "then" not in current:
                raise ConfigurationError("Для if обязательны condition и then")
            visit(current["condition"], depth + 1)
            visit(current["then"], depth + 1)
            if "else" in current:
                visit(current["else"], depth + 1)
            return

        if set(current) != {"op", "args"}:
            raise ConfigurationError(f"Оператор {op} должен содержать только op и args")
        args = current["args"]
        if not isinstance(args, list):
            raise ConfigurationError(f"Оператор {op} должен содержать массив args")
        exact = {
            "sub": 2, "div": 2, "eq": 2, "ne": 2, "gt": 2, "ge": 2,
            "lt": 2, "le": 2, "in": 2, "implies": 2, "not": 1,
        }
        if op in exact and len(args) != exact[op]:
            raise ConfigurationError(f"Оператор {op} ожидает аргументов: {exact[op]}")
        if op in {"add", "mul", "and", "or"} and len(args) < 2:
            raise ConfigurationError(f"Оператор {op} требует минимум два аргумента")
        for child in args:
            visit(child, depth + 1)

    visit(node, 1)

#определяет тип результата выражения и проверяет операнды
def infer_expression_type(node, argument_types, parameter_types=None):
    parameter_types = parameter_types or {}

    if node is None:
        return "NULL"
    if isinstance(node, bool):
        return "BOOLEAN"
    if isinstance(node, (int, float, Decimal)):
        return "NUMBER"
    if isinstance(node, str):
        return "STRING"
    if isinstance(node, list):
        return "LIST"
    if not isinstance(node, dict):
        return "ANY"

    if "arg" in node:
        return argument_types.get(node["arg"], "ANY")
    if "parameter" in node:
        return parameter_types.get(node["parameter"], "ANY")
    if "const" in node:
        return _python_type(node["const"])

    op = node["op"]
    if op == "if":
        condition_type = infer_expression_type(node["condition"], argument_types, parameter_types)
        if condition_type not in {"BOOLEAN", "ANY"}:
            raise ConfigurationError("Условие if должно иметь тип BOOLEAN")
        then_type = infer_expression_type(node["then"], argument_types, parameter_types)
        else_type = infer_expression_type(node.get("else", True), argument_types, parameter_types)
        if not _compatible(then_type, else_type):
            raise ConfigurationError("Ветви then и else в if должны иметь совместимые типы")
        return then_type if then_type != "ANY" else else_type

    types = [infer_expression_type(x, argument_types, parameter_types) for x in node["args"]]
    if op in {"add", "sub", "mul", "div"}:
        if any(t not in {"NUMBER", "ANY"} for t in types):
            raise ConfigurationError(f"Оператор {op} принимает только числа")
        return "NUMBER"
    if op in {"and", "or", "not", "implies"}:
        if any(t not in {"BOOLEAN", "ANY"} for t in types):
            raise ConfigurationError(f"Оператор {op} принимает только логические значения")
        return "BOOLEAN"
    if op == "in":
        left, right = types
        if right not in {"STRING", "LIST", "ANY"}:
            raise ConfigurationError("Правая часть оператора in должна быть строкой или списком")
        if right == "STRING" and left not in {"STRING", "ANY"}:
            raise ConfigurationError("Для поиска подстроки оператор in требует строку слева")
        return "BOOLEAN"
    if op in {"eq", "ne", "gt", "ge", "lt", "le"}:
        left, right = types
        if not _compatible(left, right):
            raise ConfigurationError(f"Несовместимые типы сравнения: {left} и {right}")
        if op in {"gt", "ge", "lt", "le"}:
            allowed = {"NUMBER", "STRING", "ANY"}
            if left not in allowed or right not in allowed:
                raise ConfigurationError(f"Оператор {op} поддерживает только числа или строки")
        return "BOOLEAN"
    raise ConfigurationError(f"Неизвестный оператор: {op}")


def _decimal(value):
    if isinstance(value, bool):
        raise ConfigurationError("Логическое значение нельзя использовать как число")
    try:
        result = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        raise ConfigurationError(f"Ожидалось числовое значение, получено: {value!r}")
    if not result.is_finite():
        raise ConfigurationError("Числовое значение должно быть конечным")
    return result


def _require_bool(value, operator):
    if not isinstance(value, bool):
        raise ConfigurationError(f"Оператор {operator} ожидает BOOLEAN, получено {_python_type(value)}")
    return value

# принимает дерево выражения, и словарь со значениями аргументов
def evaluate(node, env):
    if not isinstance(node, dict):
        return node
    if "arg" in node:
        key = node["arg"]
        if key not in env or env[key] is None:
            raise ConfigurationError(f"Не задано значение аргумента {key}")
        return env[key]
    if "parameter" in node:
        params = env.get("__params__", {})
        code = node["parameter"]
        if code not in params or params[code] is None:
            raise ConfigurationError(f"Не задан параметр {code}")
        return params[code]
    if "const" in node:
        return node["const"]

    op = node["op"]
    if op == "if":
        condition = _require_bool(evaluate(node["condition"], env), "if")
        branch = node["then"] if condition else node.get("else", True)
        return evaluate(branch, env)

    args = node["args"]
    if op == "and":
        for child in args:
            if not _require_bool(evaluate(child, env), "and"):
                return False
        return True
    if op == "or":
        for child in args:
            if _require_bool(evaluate(child, env), "or"):
                return True
        return False
    if op == "not":
        return not _require_bool(evaluate(args[0], env), "not")

    # импликация ВАЖНО
    if op == "implies":
        left = _require_bool(evaluate(args[0], env), "implies")
        right = _require_bool(evaluate(args[1], env), "implies")
        return (not left) or right
#рекурсивный вызов
    values = [evaluate(child, env) for child in args]
    if op in {"add", "sub", "mul", "div"}:
        nums = [_decimal(value) for value in values]
        if op == "add":
            return sum(nums, Decimal("0"))
        if op == "sub":
            return nums[0] - nums[1]
        if op == "mul":
            result = Decimal("1")
            for number in nums:
                result *= number
            return result
        if nums[1] == 0:
            raise ConfigurationError("Деление на ноль в ограничении")
        return nums[0] / nums[1]

    left, right = values
    if op in {"eq", "ne"}:
        if _python_type(left) != _python_type(right) and not (
            _python_type(left) == _python_type(right) == "NUMBER"
        ):
            raise ConfigurationError(f"Несовместимые типы в операторе {op}")
        return left == right if op == "eq" else left != right
    if op in {"gt", "ge", "lt", "le"}:
        left_type, right_type = _python_type(left), _python_type(right)
        if left_type != right_type or left_type not in {"NUMBER", "STRING"}:
            raise ConfigurationError(f"Оператор {op} поддерживает сравнение двух чисел или двух строк")
        if left_type == "NUMBER":
            left, right = _decimal(left), _decimal(right)
        return {"gt": lambda: left > right, "ge": lambda: left >= right,
                "lt": lambda: left < right, "le": lambda: left <= right}[op]()
    if op == "in":
        if isinstance(right, str):
            if not isinstance(left, str):
                raise ConfigurationError("При строковой правой части in левая часть тоже должна быть строкой")
            return left in right
        if isinstance(right, (list, tuple, set)):
            return left in right
        raise ConfigurationError("Правая часть in должна быть строкой или списком")
    raise ConfigurationError(f"Неизвестный оператор: {op}")


def _parameter_type(parameter):
    if parameter.data_type in {"INTEGER", "REAL"}:
        return "NUMBER"
    if parameter.data_type in {"STRING", "ENUM"}:
        return "STRING"
    if parameter.data_type == "BOOLEAN":
        return "BOOLEAN"
    return "ANY"

#связь моделей с интерпретатором , подставляет фактические аргументы
def _resolve_actual(source, values, parameter_types):
    if not isinstance(source, dict) or len(source) != 1:
        raise ConfigurationError("Фактический аргумент должен содержать ровно один источник")
    if "parameter" in source:
        code = source["parameter"]
        if code not in values:
            raise ConfigurationError(f"В конфигурации отсутствует параметр {code}")
        return values[code]
    if "constant" in source:
        return source["constant"]
    if "enum" in source:
        if not isinstance(source["enum"], str):
            raise ConfigurationError("Значение enum должно быть строкой")
        return source["enum"]
    if "expression" in source:
        expression = source["expression"]
        validate_expression(expression, set(), set(values))
        expression_type = infer_expression_type(expression, {}, parameter_types)
        if expression_type == "LIST":
            raise ConfigurationError("Список нельзя передавать как фактическое значение функции")
        return evaluate(expression, {"__params__": values})
    raise ConfigurationError("Источник: parameter, constant, enum или expression")

# получения характеристик авто
def get_variant_values(variant_product_id):
    rows = VariantParameterValue.query.filter_by(variant_product_id=variant_product_id).all()
    return {row.parameter.code: row.value() for row in rows}

# полная проверка варианта исполнения: роль, принадлежность параметров, типы, диапазоны и ограничения
def check_variant(variant_product_id):
    role = ProductConfigurationRole.query.filter_by(product_id=variant_product_id).first()
    if not role or role.role != "CONFIGURATION_VARIANT" or not role.template_product_id:
        raise ConfigurationError("Проверяемое изделие не является вариантом исполнения")

    template_role = ProductConfigurationRole.query.filter_by(
        product_id=role.template_product_id
    ).first()
    if not template_role or template_role.role != "CONFIGURABLE_TEMPLATE":
        raise ConfigurationError("Базовое изделие варианта не зарегистрировано как шаблон")

    template_id = role.template_product_id
    template_params = TemplateParameter.query.filter_by(
        template_product_id=template_id, is_active=True
    ).all()
    template_by_id = {row.parameter_id: row for row in template_params}
    template_by_code = {row.parameter.code: row for row in template_params}
    stored_rows = VariantParameterValue.query.filter_by(
        variant_product_id=variant_product_id
    ).all()
    errors = []
    values = {}

    for row in stored_rows:
        tp = template_by_id.get(row.parameter_id)
        if tp is None:
            errors.append({"code": "UNKNOWN_PARAMETER", "parameter": row.parameter.code,
                           "message": "Параметр не входит в активный состав конфигурации шаблона"})
            continue
        p = row.parameter
        raw_columns = [row.value_integer, row.value_real, row.value_string,
                       row.value_boolean, row.enum_value_id]
        if sum(value is not None for value in raw_columns) != 1:
            errors.append({"code": "VALUE_STORAGE", "parameter": p.code,
                           "message": "Для параметра должно быть заполнено ровно одно поле значения"})
            continue
        expected_column = {
            "INTEGER": 0, "REAL": 1, "STRING": 2, "BOOLEAN": 3, "ENUM": 4,
        }.get(p.data_type)
        if expected_column is None or raw_columns[expected_column] is None:
            errors.append({"code": "VALUE_TYPE", "parameter": p.code,
                           "message": f"Значение не соответствует типу параметра {p.data_type}"})
            continue
        if p.data_type == "ENUM":
            if not row.enum_value or row.enum_value.enumeration_id != p.enumeration_id:
                errors.append({"code": "ENUM_VALUE", "parameter": p.code,
                               "message": "Значение перечисления не принадлежит справочнику параметра"})
                continue
        value = row.value()
        values[p.code] = value

    for tp in template_params:
        p = tp.parameter
        value = values.get(p.code)
        if tp.is_required and value is None:
            errors.append({"code": "REQUIRED", "parameter": p.code,
                           "message": f"Не задан обязательный параметр «{p.name}»"})
            continue
        if value is None:
            continue
        if p.data_type == "INTEGER":
            if isinstance(value, bool) or not isinstance(value, int):
                errors.append({"code": "VALUE_TYPE", "parameter": p.code,
                               "message": f"{p.name}: требуется целое число"})
                continue
        elif p.data_type == "REAL":
            try:
                number = _decimal(value)
            except ConfigurationError as exc:
                errors.append({"code": "VALUE_TYPE", "parameter": p.code, "message": str(exc)})
                continue
        elif p.data_type == "STRING" and not isinstance(value, str):
            errors.append({"code": "VALUE_TYPE", "parameter": p.code,
                           "message": f"{p.name}: требуется строка"})
            continue
        elif p.data_type == "BOOLEAN" and not isinstance(value, bool):
            errors.append({"code": "VALUE_TYPE", "parameter": p.code,
                           "message": f"{p.name}: требуется логическое значение"})
            continue
        elif p.data_type == "ENUM" and not isinstance(value, str):
            errors.append({"code": "VALUE_TYPE", "parameter": p.code,
                           "message": f"{p.name}: требуется значение перечисления"})
            continue
        if p.data_type in {"INTEGER", "REAL"}:
            number = _decimal(value)
            if tp.min_value is not None and number < Decimal(str(tp.min_value)):
                errors.append({"code": "MIN", "parameter": p.code,
                               "message": f"{p.name}: значение меньше {tp.min_value}"})
            if tp.max_value is not None and number > Decimal(str(tp.max_value)):
                errors.append({"code": "MAX", "parameter": p.code,
                               "message": f"{p.name}: значение больше {tp.max_value}"})

    parameter_types = {code: _parameter_type(tp.parameter) for code, tp in template_by_code.items()}
    constraints = ProductConstraint.query.filter_by(
        template_product_id=template_id, is_active=True
    ).all()
    for constraint in constraints:
        try:
            call = constraint.call
            if not call or not call.function:
                raise ConfigurationError("Не найден вызов или функция ограничения")
            function = call.function
            if function.result_type != "BOOLEAN":
                raise ConfigurationError("Функция ограничения должна иметь result_type BOOLEAN")

            formal_by_name = {arg.name: arg for arg in function.arguments}
            actual = {arg.argument_name: json.loads(arg.source_json) for arg in call.actual_arguments}
            if set(actual) != set(formal_by_name):
                raise ConfigurationError("Фактические аргументы не совпадают с формальными")

            env = {}
            for name, source in actual.items():
                value = _resolve_actual(source, values, parameter_types)
                expected_type = formal_by_name[name].data_type
                actual_type = _python_type(value)
                compatible = (
                    expected_type == "ANY"
                    or (expected_type == "NUMBER" and actual_type == "NUMBER")
                    or (expected_type == "STRING" and actual_type == "STRING")
                    or (expected_type == "BOOLEAN" and actual_type == "BOOLEAN")
                )
                if not compatible:
                    raise ConfigurationError(
                        f"Аргумент {name}: ожидался {expected_type}, получен {actual_type}"
                    )
                env[name] = value

            expression = json.loads(function.expression_json)
            validate_expression(expression, set(formal_by_name))
            argument_types = {name: arg.data_type for name, arg in formal_by_name.items()}
            result_type = infer_expression_type(expression, argument_types)
            if result_type != "BOOLEAN":
                raise ConfigurationError("Выражение функции должно возвращать BOOLEAN")
            result = evaluate(expression, env)
            if not isinstance(result, bool):
                raise ConfigurationError("Функция ограничения вернула не BOOLEAN")
            if not result:
                errors.append({"code": "CONSTRAINT", "constraint_id": constraint.id_constraint,
                               "description": constraint.description,
                               "message": constraint.error_message})
        except Exception as exc:
            errors.append({"code": "EVALUATION", "constraint_id": constraint.id_constraint,
                           "description": constraint.description,
                           "message": f"Не удалось вычислить ограничение: {exc}"})

    return {
        "valid": len(errors) == 0,
        "variant_product_id": variant_product_id,
        "template_product_id": template_id,
        "errors": errors,
        "checked_constraints": len(constraints),
    }
