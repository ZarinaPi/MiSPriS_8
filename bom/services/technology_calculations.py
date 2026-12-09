
"""Расчёты маршрутных технологий.

Содержит бизнес-логику:
FIND_TM, MR_Q, SUM_MR, TR_TO и CALCULATE_TM_COST.

HTTP-запросы и Flask Blueprint здесь не используются.
"""

from decimal import Decimal

from ..models.product import Product
from ..models.product_operation import (
    ProductOperation,
    PurchasePosition,
    RoutePosition,
)


ZERO = Decimal("0")
ONE = Decimal("1")


def _decimal(value):
    """Безопасное преобразование значения в Decimal."""
    return Decimal(str(value))


def _validate_quantity(quantity):
    """Проверяет количество для расчёта."""
    quantity = _decimal(quantity)

    if not quantity.is_finite() or quantity <= ZERO:
        raise ValueError("Количество должно быть положительным числом")

    return quantity


def _get_product(product_id):
    """Получает изделие или сообщает об отсутствии."""
    product = Product.query.get(product_id)

    if product is None:
        raise LookupError(f"Изделие с id={product_id} не найдено")

    return product


def _get_position(position_id):
    """Получает технологическую позицию."""
    position = ProductOperation.query.get(position_id)

    if position is None:
        raise LookupError(
            f"Технологическая позиция с id={position_id} не найдена"
        )

    return position


def _get_root_positions(product_id):
    """
    Определяет начальные позиции изделия.

    Начинаем с операций, результат которых не используется
    другой операцией этого же изделия.

    Закупные позиции, не подключённые к операциям,
    также учитываются как самостоятельные ресурсы.
    """

    positions = (
        ProductOperation.query
        .filter_by(product_id=product_id)
        .order_by(ProductOperation.sequence_number)
        .all()
    )

    route_positions = [
        item for item in positions
        if isinstance(item, RoutePosition)
    ]

    purchase_positions = [
        item for item in positions
        if isinstance(item, PurchasePosition)
    ]

    consumed_ids = set()

    for route in route_positions:
        for resource in route.input_resources:
            source = resource.in_to

            if source.product_id == product_id:
                consumed_ids.add(source.id_to)

    roots = [
        route for route in route_positions
        if route.id_to not in consumed_ids
    ]

    # Если операции есть, но конечных операций нет,
    # вероятно, в графе присутствует цикл.
    if route_positions and not roots:
        raise ValueError(
            "Не удалось определить конечные операции. "
            "Проверьте циклические зависимости."
        )

    roots.extend(
        purchase for purchase in purchase_positions
        if purchase.id_to not in consumed_ids
    )

    return roots


def _required_resource_quantity(resource, output_quantity):
    """
    Рассчитывает количество входного ресурса.

    Формула:
    Qрес = Qвых * consumption / for_quantity
    """

    return (
        output_quantity
        * _decimal(resource.consumption)
        / _decimal(resource.for_quantity)
    )


def _expand_position(position, quantity, path=None):
    """
    Рекурсивно раскрывает технологическую позицию.

    Возвращает дерево позиций с количеством каждого ресурса.
    """

    if path is None:
        path = set()

    if position.id_to in path:
        raise ValueError(
            f"Обнаружена циклическая зависимость "
            f"в позиции {position.id_to}"
        )

    current_path = path | {position.id_to}

    result = {
        "position": position.to_dict(),
        "required_quantity": str(quantity),
        "inputs": [],
    }

    if isinstance(position, PurchasePosition):
        return result

    if not isinstance(position, RoutePosition):
        raise ValueError(
            f"Неизвестный тип позиции {position.position_type}"
        )

    for resource in position.input_resources:
        source = resource.in_to

        required = _required_resource_quantity(
            resource,
            quantity,
        )

        result["inputs"].append({
            "consumption": str(resource.consumption),
            "for_quantity": str(resource.for_quantity),
            "unit": (
                resource.unit.short_name
                if resource.unit else None
            ),
            "required_quantity": str(required),
            "source": _expand_position(
                source,
                required,
                current_path,
            ),
        })

    return result


def _collect_material_occurrences(position, quantity, result, path=None):
    """
    Собирает все вхождения закупных позиций.

    Каждое вхождение сохраняется отдельно, чтобы не потерять
    различия в закупных ценах разных позиций.
    """

    if path is None:
        path = set()

    if position.id_to in path:
        raise ValueError(
            f"Циклическая зависимость в позиции {position.id_to}"
        )

    current_path = path | {position.id_to}

    if isinstance(position, PurchasePosition):
        result.append({
            "purchase_position": position,
            "product": position.product,
            "quantity": quantity,
            "unit": None,
        })
        return

    if not isinstance(position, RoutePosition):
        raise ValueError("Неизвестный тип технологической позиции")

    for resource in position.input_resources:
        source = resource.in_to

        required = _required_resource_quantity(
            resource,
            quantity,
        )

        if isinstance(source, PurchasePosition):
            result.append({
                "purchase_position": source,
                "product": source.product,
                "quantity": required,
                "unit": resource.unit,
            })

        else:
            _collect_material_occurrences(
                source,
                required,
                result,
                current_path,
            )


def _collect_labor_occurrences(position, quantity, result, path=None):
    """Рекурсивно собирает все производственные операции."""

    if path is None:
        path = set()

    if position.id_to in path:
        raise ValueError(
            f"Циклическая зависимость в позиции {position.id_to}"
        )

    current_path = path | {position.id_to}

    if isinstance(position, PurchasePosition):
        return

    if not isinstance(position, RoutePosition):
        raise ValueError("Неизвестный тип технологической позиции")

    labor_time = position.calculate_labor(quantity)

    result.append({
        "position": position,
        "quantity": quantity,
        "setup_time": _decimal(position.setup_time),
        "unit_time": _decimal(position.unit_time) * quantity,
        "labor_time": labor_time,
    })

    for resource in position.input_resources:
        source = resource.in_to

        required = _required_resource_quantity(
            resource,
            quantity,
        )

        _collect_labor_occurrences(
            source,
            required,
            result,
            current_path,
        )


# ============================================================
# FIND_TM
# ============================================================

def FIND_TM(pIdEl):
    """
    Находит полный технологический маршрут изделия.

    Включает вложенные операции и закупные позиции.
    """

    product = _get_product(pIdEl)
    roots = _get_root_positions(pIdEl)

    positions = [
        _expand_position(item, ONE)
        for item in roots
    ]

    return {
        "product_id": product.id_product,
        "product_name": product.name,
        "designation": product.designation,
        "positions": positions,
    }


# ============================================================
# MR_Q
# ============================================================

def MR_Q(pIdTO, pQ):
    """
    Рассчитывает нормы расхода ресурсов одной операции.

    pIdTO — идентификатор технологической операции.
    pQ — количество результата операции.
    """

    quantity = _validate_quantity(pQ)
    operation = _get_position(pIdTO)

    if not isinstance(operation, RoutePosition):
        raise ValueError(
            "Расчёт входных ресурсов доступен только "
            "для производственной операции"
        )

    resources = []

    for resource in operation.input_resources:
        required = _required_resource_quantity(
            resource,
            quantity,
        )

        resources.append({
            "source_position": resource.in_to.to_dict(),
            "consumption": str(resource.consumption),
            "for_quantity": str(resource.for_quantity),
            "required_quantity": str(required),
            "unit_id": resource.unit_id,
            "unit": (
                resource.unit.short_name
                if resource.unit else None
            ),
        })

    return {
        "operation_id": operation.id_to,
        "product_id": operation.product_id,
        "sequence_number": operation.sequence_number,
        "output_quantity": str(quantity),
        "resources": resources,
    }


# ============================================================
# SUM_MR
# ============================================================

def SUM_MR(pIdEl, pQ):
    """
    Рассчитывает сводную потребность в материальных ресурсах
    для всего изделия с учётом вложенности.

    Одинаковые материалы суммируются по изделию и единице
    измерения.
    """

    quantity = _validate_quantity(pQ)
    product = _get_product(pIdEl)
    roots = _get_root_positions(pIdEl)

    occurrences = []

    for position in roots:
        _collect_material_occurrences(
            position,
            quantity,
            occurrences,
        )

    totals = {}

    for occurrence in occurrences:
        material = occurrence["product"]
        unit = occurrence["unit"]

        unit_id = unit.id_ei if unit else None
        unit_name = unit.short_name if unit else None

        key = (material.id_product, unit_id)

        if key not in totals:
            totals[key] = {
                "product_id": material.id_product,
                "name": material.name,
                "designation": material.designation,
                "unit_id": unit_id,
                "unit": unit_name,
                "quantity": ZERO,
            }

        totals[key]["quantity"] += occurrence["quantity"]

    materials = []

    for item in totals.values():
        materials.append({
            **item,
            "quantity": str(item["quantity"]),
        })

    return {
        "product_id": product.id_product,
        "product_name": product.name,
        "requested_quantity": str(quantity),
        "materials": materials,
    }


# ============================================================
# TR_TO
# ============================================================

def TR_TO(pIdEl, pQ):
    """
    Рассчитывает сводную трудоёмкость изготовления изделия.

    Учитывает:
    - подготовительно-заключительное время;
    - штучное время;
    - вложенные производственные операции;
    - профессию и квалификацию.

    Подготовительно-заключительное время учитывается
    один раз на каждую партию операции.
    """

    quantity = _validate_quantity(pQ)
    product = _get_product(pIdEl)
    roots = _get_root_positions(pIdEl)

    occurrences = []

    for position in roots:
        _collect_labor_occurrences(
            position,
            quantity,
            occurrences,
        )

    totals = {}

    for occurrence in occurrences:
        operation = occurrence["position"]

        profession = operation.profession
        profession_id = operation.profession_class_id
        qualification = operation.qualification

        qualification_name = (
            qualification.value
            if hasattr(qualification, "value")
            else str(qualification)
        )

        key = (profession_id, qualification_name)

        if key not in totals:
            totals[key] = {
                "profession_id": profession_id,
                "profession": profession.name,
                "qualification": qualification_name,
                "setup_time": ZERO,
                "unit_time": ZERO,
                "total_time": ZERO,
                "operation_count": 0,
            }

        item = totals[key]

        item["setup_time"] += occurrence["setup_time"]
        item["unit_time"] += occurrence["unit_time"]
        item["total_time"] += occurrence["labor_time"]
        item["operation_count"] += 1

    labor = []

    total_time = ZERO

    for item in totals.values():
        total_time += item["total_time"]

        labor.append({
            **item,
            "setup_time": str(item["setup_time"]),
            "unit_time": str(item["unit_time"]),
            "total_time": str(item["total_time"]),
        })

    return {
        "product_id": product.id_product,
        "product_name": product.name,
        "requested_quantity": str(quantity),
        "time_unit": "hour",
        "total_labor_time": str(total_time),
        "labor_resources": labor,
    }


# ============================================================
# CALCULATE_TM_COST
# ============================================================

def CALCULATE_TM_COST(pIdEl, pQ):
    """
    Рассчитывает себестоимость технологического процесса.

    Учитывает:
    - стоимость закупных материальных ресурсов;
    - стоимость труда по тарифной ставке профессии.

    Если цена или тариф не заданы, итоговая стоимость
    возвращается как None, чтобы не выдавать неполный
    расчёт за окончательную себестоимость.
    """

    quantity = _validate_quantity(pQ)
    product = _get_product(pIdEl)
    roots = _get_root_positions(pIdEl)

    # Материальные ресурсы
    material_occurrences = []

    for position in roots:
        _collect_material_occurrences(
            position,
            quantity,
            material_occurrences,
        )

    material_cost = ZERO
    unpriced_materials = []
    material_details = []

    for occurrence in material_occurrences:
        purchase = occurrence["purchase_position"]
        material = occurrence["product"]
        amount = occurrence["quantity"]

        price = purchase.effective_price()

        if price is None:
            unpriced_materials.append({
                "product_id": material.id_product,
                "product_name": material.name,
                "purchase_position_id": purchase.id_to,
                "quantity": str(amount),
            })
            continue

        cost = amount * _decimal(price)
        material_cost += cost

        material_details.append({
            "product_id": material.id_product,
            "product_name": material.name,
            "purchase_position_id": purchase.id_to,
            "quantity": str(amount),
            "unit_price": str(price),
            "cost": str(cost),
        })

    # Трудовые ресурсы
    labor_occurrences = []

    for position in roots:
        _collect_labor_occurrences(
            position,
            quantity,
            labor_occurrences,
        )

    labor_cost = ZERO
    unpriced_labor = []
    labor_details = []

    for occurrence in labor_occurrences:
        operation = occurrence["position"]
        profession = operation.profession

        rate = profession.hourly_rate
        time = occurrence["labor_time"]

        if rate is None:
            unpriced_labor.append({
                "profession_id": profession.id,
                "profession": profession.name,
                "operation_id": operation.id_to,
                "labor_time": str(time),
            })
            continue

        cost = time * _decimal(rate)
        labor_cost += cost

        labor_details.append({
            "profession": profession.name,
            "operation_id": operation.id_to,
            "labor_time": str(time),
            "hourly_rate": str(rate),
            "cost": str(cost),
        })

    complete = (
        not unpriced_materials
        and not unpriced_labor
    )

    total_cost = (
        material_cost + labor_cost
        if complete else None
    )

    return {
        "product_id": product.id_product,
        "product_name": product.name,
        "requested_quantity": str(quantity),
        "currency": "RUB",
        "material_cost": str(material_cost),
        "labor_cost": str(labor_cost),
        "total_cost": (
            str(total_cost)
            if total_cost is not None else None
        ),
        "calculation_complete": complete,
        "material_details": material_details,
        "labor_details": labor_details,
        "unpriced_materials": unpriced_materials,
        "unpriced_labor": unpriced_labor,
    }
