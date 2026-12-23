"""
Display Logic Module for Conditional Schema Branching

Validation and evaluation logic for conditional annotation schemas, which show
or hide themselves according to the answers given to other schemas.

Key Components:
- DisplayLogicCondition: Represents a single condition (e.g., "schema X equals 'Yes'")
- DisplayLogicRule: Represents a complete rule with multiple conditions and AND/OR logic
- DisplayLogicValidator: Validates display_logic configurations
- DisplayLogicEvaluator: Evaluates conditions at runtime

Example Configuration:
    display_logic:
      show_when:
        - schema: contains_pii
          operator: equals
          value: "Yes"
      logic: all  # 'all' = AND, 'any' = OR

An item of ``show_when`` may also be a group, nested to any depth up to
``MAX_GROUP_DEPTH``::

      show_when:
        - schema: age
          operator: gte
          value: 18
        - any:
            - {schema: country, operator: equals, value: US}
            - not: {schema: consent_region, operator: empty}
"""

import re
import logging
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Set, Tuple, Union

logger = logging.getLogger(__name__)

# Supported operators and their descriptions
SUPPORTED_OPERATORS = {
    # Value comparison
    "equals": "Exact value match (single value or list of values)",
    "not_equals": "Value doesn't match any specified values",

    # Collection operators
    "contains": "List/text contains value(s)",
    "not_contains": "List/text doesn't contain value(s)",

    # Regex
    "matches": "Regex pattern match",

    # Numeric comparison
    "gt": "Greater than",
    "gte": "Greater than or equal",
    "lt": "Less than",
    "lte": "Less than or equal",
    "in_range": "Value is within range (inclusive)",
    "not_in_range": "Value is outside range",

    # Emptiness
    "empty": "Field is empty or not set",
    "not_empty": "Field has a value",

    # Text length
    "length_gt": "Text length greater than",
    "length_lt": "Text length less than",
    "length_in_range": "Text length within range (inclusive)",

    # Number of options selected (multiselect, ranking, ...)
    "count_gt": "Number of selected options greater than",
    "count_lt": "Number of selected options less than",
    "count_equals": "Number of selected options equal to",
}

#: Keys that make a ``show_when`` item a group instead of a condition.
GROUP_KEYS = ("all", "any", "not")

#: Deepest nesting of groups accepted.
MAX_GROUP_DEPTH = 8

_COUNT_OPERATORS = ("count_gt", "count_lt", "count_equals")


def group_key(item: Any) -> Optional[str]:
    """``all`` / ``any`` / ``not`` when ``item`` is a group, else None."""
    if not isinstance(item, dict) or "schema" in item:
        return None
    keys = [k for k in GROUP_KEYS if k in item]
    return keys[0] if len(keys) == 1 and len(item) == 1 else None


def group_items(item: Dict[str, Any]) -> List[Any]:
    """The items inside a group. ``not`` takes one item or a list (all of
    which must hold for the negation to fail)."""
    key = group_key(item)
    inner = item[key]
    if key == "not" and isinstance(inner, dict):
        return [inner]
    return inner if isinstance(inner, list) else []


def iter_leaf_conditions(items: Any, path: str = "show_when"):
    """Every plain condition in a ``show_when`` list, with its config path,
    descending into groups."""
    for i, item in enumerate(items or []):
        here = f"{path}[{i}]"
        key = group_key(item)
        if key:
            sub_path = f"{here}.{key}"
            yield from iter_leaf_conditions(group_items(item), sub_path)
        elif isinstance(item, dict):
            yield here, item


def structure_errors(items: Any, path: str = "show_when", depth: int = 0) -> List[str]:
    """Shape problems in a ``show_when`` list (groups and leaves), without
    checking operator values."""
    errors: List[str] = []
    if not isinstance(items, list):
        return [f"{path} must be a list of conditions"]
    if not items:
        return [f"{path} must have at least one condition"]
    if depth > MAX_GROUP_DEPTH:
        return [f"{path}: groups nest deeper than {MAX_GROUP_DEPTH}"]
    for i, item in enumerate(items):
        here = f"{path}[{i}]"
        if not isinstance(item, dict):
            errors.append(f"{here} must be a dictionary")
            continue
        if "schema" not in item and any(k in item for k in GROUP_KEYS):
            key = group_key(item)
            if key is None:
                errors.append(f"{here}: a group has exactly one of all / any / not, and nothing else")
                continue
            inner = item[key]
            if key == "not" and isinstance(inner, dict):
                inner = [inner]
            errors.extend(structure_errors(inner, f"{here}.{key}", depth + 1))
    return errors


def _is_number(v: Any) -> bool:
    """An int or float, not a bool and not a numeric string."""
    return isinstance(v, (int, float)) and not isinstance(v, bool)


@dataclass
class DisplayLogicCondition:
    """
    Represents a single condition in a display logic rule.

    Attributes:
        schema: Name of the schema to watch
        operator: Comparison operator (equals, contains, gt, etc.)
        value: Value(s) to compare against (can be single value, list, or range)
        case_sensitive: Whether text comparisons are case-sensitive (default: False)
    """
    schema: str
    operator: str
    value: Any = None
    case_sensitive: bool = False

    def __post_init__(self):
        """Validate the condition after initialization."""
        if self.operator not in SUPPORTED_OPERATORS:
            raise ValueError(f"Unsupported operator: {self.operator}. "
                           f"Supported operators: {list(SUPPORTED_OPERATORS.keys())}")

        # Validate operator-specific requirements
        if self.operator in ("empty", "not_empty"):
            # These operators don't require a value
            pass
        elif self.operator in ("in_range", "not_in_range", "length_in_range"):
            # Range operators require a list of exactly 2 values
            if not isinstance(self.value, (list, tuple)) or len(self.value) != 2:
                raise ValueError(f"Operator '{self.operator}' requires a range value "
                               f"as [min, max], got: {self.value}")
            # Validate that range values are numeric
            for v in self.value:
                if not _is_number(v):
                    raise ValueError(f"Operator '{self.operator}' requires numeric range values, "
                                   f"got: {self.value}")
        elif self.operator in ("gt", "gte", "lt", "lte", "length_gt", "length_lt") + _COUNT_OPERATORS:
            # Numeric operators require numeric values
            if self.value is None:
                raise ValueError(f"Operator '{self.operator}' requires a numeric value")
            if not _is_number(self.value):
                raise ValueError(f"Operator '{self.operator}' requires a numeric value, "
                               f"got: {type(self.value).__name__} '{self.value}'")
        elif self.value is None and self.operator not in ("empty", "not_empty"):
            raise ValueError(f"Operator '{self.operator}' requires a value")

    def to_dict(self) -> Dict[str, Any]:
        """Convert condition to dictionary for serialization."""
        result = {
            "schema": self.schema,
            "operator": self.operator,
        }
        if self.value is not None:
            result["value"] = self.value
        if self.case_sensitive:
            result["case_sensitive"] = True
        return result

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "DisplayLogicCondition":
        """Create a condition from a dictionary."""
        return cls(
            schema=data["schema"],
            operator=data["operator"],
            value=data.get("value"),
            case_sensitive=data.get("case_sensitive", False)
        )


@dataclass
class DisplayLogicGroup:
    """``all`` / ``any`` / ``not`` over nested items (conditions or groups)."""
    logic: str
    items: List[Any] = field(default_factory=list)

    def leaves(self):
        for item in self.items:
            if isinstance(item, DisplayLogicGroup):
                yield from item.leaves()
            else:
                yield item

    def to_dict(self) -> Dict[str, Any]:
        inner = [i.to_dict() for i in self.items]
        if self.logic == "not" and len(inner) == 1:
            return {"not": inner[0]}
        return {self.logic: inner}


def _parse_item(data: Any, depth: int = 0):
    key = group_key(data)
    if key:
        if depth >= MAX_GROUP_DEPTH:
            raise ValueError(f"display logic groups nest deeper than {MAX_GROUP_DEPTH}")
        items = [_parse_item(d, depth + 1) for d in group_items(data)]
        if not items:
            raise ValueError(f"an empty '{key}' group")
        return DisplayLogicGroup(logic=key, items=items)
    if not isinstance(data, dict):
        raise ValueError(f"a condition must be a mapping, got {data!r}")
    return DisplayLogicCondition.from_dict(data)


@dataclass
class DisplayLogicRule:
    """
    Represents a complete display logic rule with multiple conditions.

    Attributes:
        conditions: List of DisplayLogicCondition objects
        logic: 'all' (AND) or 'any' (OR) - how to combine conditions
    """
    conditions: List[DisplayLogicCondition] = field(default_factory=list)
    logic: str = "all"  # 'all' = AND, 'any' = OR

    def __post_init__(self):
        """Validate the rule after initialization."""
        if self.logic not in ("all", "any"):
            raise ValueError(f"Invalid logic type: {self.logic}. Must be 'all' or 'any'")

    def leaves(self) -> List[DisplayLogicCondition]:
        """Every plain condition, descending into groups."""
        out: List[DisplayLogicCondition] = []
        for item in self.conditions:
            if isinstance(item, DisplayLogicGroup):
                out.extend(item.leaves())
            else:
                out.append(item)
        return out

    def get_watched_schemas(self) -> Set[str]:
        """Return set of schema names this rule depends on."""
        return {condition.schema for condition in self.leaves()}

    def to_dict(self) -> Dict[str, Any]:
        """Convert rule to dictionary for serialization."""
        return {
            "show_when": [c.to_dict() for c in self.conditions],
            "logic": self.logic
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "DisplayLogicRule":
        """Create a rule from a dictionary (config format)."""
        show_when = data.get("show_when", [])
        conditions = [_parse_item(item) for item in show_when]

        return cls(
            conditions=conditions,
            logic=data.get("logic", "all")
        )


class DisplayLogicValidator:
    """
    Validates display_logic configurations in annotation schemes.

    Responsibilities:
    - Validate condition syntax and operators
    - Check that referenced schemas exist
    - Detect circular dependencies
    - Warn about potential issues
    """

    def __init__(self, annotation_schemes: List[Dict[str, Any]]):
        """
        Initialize the validator with all annotation schemes.

        Args:
            annotation_schemes: List of annotation scheme configurations
        """
        self.schemes = annotation_schemes
        self.schema_names = {s.get("name") for s in annotation_schemes if "name" in s}
        self.dependency_graph: Dict[str, Set[str]] = {}
        self._build_dependency_graph()

    def _build_dependency_graph(self) -> None:
        """Build a graph of schema dependencies for cycle detection."""
        for scheme in self.schemes:
            schema_name = scheme.get("name")
            if not schema_name:
                continue

            display_logic = scheme.get("display_logic", {})
            if not display_logic:
                self.dependency_graph[schema_name] = set()
                continue

            # Extract schemas this one depends on
            dependencies = set()
            show_when = display_logic.get("show_when", []) if isinstance(display_logic, dict) else []
            for _path, condition in iter_leaf_conditions(show_when):
                if "schema" in condition:
                    dependencies.add(condition["schema"])

            self.dependency_graph[schema_name] = dependencies

    def validate(self) -> Tuple[bool, List[str]]:
        """
        Validate all display_logic configurations.

        Returns:
            Tuple of (is_valid, list_of_errors)
        """
        errors = []

        for scheme in self.schemes:
            schema_name = scheme.get("name", "<unnamed>")
            display_logic = scheme.get("display_logic")

            # Skip if display_logic is not present (None) or not a dict
            if display_logic is None:
                continue
            if not isinstance(display_logic, dict):
                errors.append(f"Schema '{schema_name}': display_logic must be a dictionary")
                continue

            # Validate structure (including empty dict - which is invalid)
            structure_errors = self._validate_structure(schema_name, display_logic)
            errors.extend(structure_errors)

            # Validate referenced schemas exist
            reference_errors = self._validate_references(schema_name, display_logic)
            errors.extend(reference_errors)

        # Check for circular dependencies
        cycle_errors = self._detect_cycles()
        errors.extend(cycle_errors)

        return len(errors) == 0, errors

    def _validate_structure(self, schema_name: str, display_logic: Dict) -> List[str]:
        """Validate the structure of a display_logic configuration."""
        errors = []

        # Must have show_when
        if "show_when" not in display_logic:
            errors.append(f"Schema '{schema_name}': display_logic must have 'show_when' field")
            return errors

        show_when = display_logic["show_when"]
        if not isinstance(show_when, list):
            errors.append(f"Schema '{schema_name}': 'show_when' must be a list of conditions")
            return errors

        if len(show_when) == 0:
            errors.append(f"Schema '{schema_name}': 'show_when' must have at least one condition")
            return errors

        shape = structure_errors(show_when)
        if shape:
            return [f"Schema '{schema_name}': {e}" for e in shape]

        # Validate each condition
        for path, condition in iter_leaf_conditions(show_when):
            prefix = f"Schema '{schema_name}', {path}"

            # Required fields
            if "schema" not in condition:
                errors.append(f"{prefix}: missing required 'schema' field")

            if "operator" not in condition:
                errors.append(f"{prefix}: missing required 'operator' field")
            elif condition["operator"] not in SUPPORTED_OPERATORS:
                errors.append(f"{prefix}: unsupported operator '{condition['operator']}'. "
                            f"Supported: {list(SUPPORTED_OPERATORS.keys())}")

            # Validate operator-specific requirements
            operator = condition.get("operator")
            if operator:
                op_errors = self._validate_operator_value(prefix, operator, condition.get("value"))
                errors.extend(op_errors)

        # Validate logic field if present
        logic = display_logic.get("logic", "all")
        if logic not in ("all", "any"):
            errors.append(f"Schema '{schema_name}': 'logic' must be 'all' or 'any', got '{logic}'")

        return errors

    def _validate_operator_value(self, prefix: str, operator: str, value: Any) -> List[str]:
        """Validate that the value is appropriate for the operator."""
        errors = []

        # Operators that don't need a value
        if operator in ("empty", "not_empty"):
            return errors

        # Range operators need [min, max]
        if operator in ("in_range", "not_in_range", "length_in_range"):
            if not isinstance(value, (list, tuple)):
                errors.append(f"{prefix}: operator '{operator}' requires a range value as [min, max]")
            elif len(value) != 2:
                errors.append(f"{prefix}: range value must have exactly 2 elements [min, max]")
            else:
                if not all(_is_number(v) for v in value):
                    # The same test the rule applies at runtime (from_dict); a
                    # quoted number passes float() here and fails there.
                    errors.append(f"{prefix}: range values must be numbers (unquoted)")
                elif value[0] > value[1]:
                    errors.append(f"{prefix}: range min ({value[0]}) is greater than max ({value[1]})")
            return errors

        # Numeric operators need numeric values
        if operator in ("gt", "gte", "lt", "lte", "length_gt", "length_lt") + _COUNT_OPERATORS:
            if value is None:
                errors.append(f"{prefix}: operator '{operator}' requires a value")
            elif not _is_number(value):
                errors.append(f"{prefix}: operator '{operator}' requires a number (unquoted, "
                              f"not true/false), got {value!r}")
            return errors

        # Regex operator needs a valid pattern
        if operator == "matches":
            if value is None:
                errors.append(f"{prefix}: operator 'matches' requires a regex pattern")
            elif not isinstance(value, str):
                errors.append(f"{prefix}: operator 'matches' requires the pattern as a string, "
                              f"got {value!r}")
            else:
                try:
                    re.compile(value)
                except re.error as e:
                    errors.append(f"{prefix}: invalid regex pattern '{value}': {e}")
            return errors

        # Other operators just need a non-None value
        if value is None:
            errors.append(f"{prefix}: operator '{operator}' requires a value")

        return errors

    def _validate_references(self, schema_name: str, display_logic: Dict) -> List[str]:
        """Validate that all referenced schemas exist."""
        errors = []
        show_when = display_logic.get("show_when", [])

        for path, condition in iter_leaf_conditions(show_when):
            ref_schema = condition.get("schema")
            # `condition.<factor>` addresses the participant's assigned
            # between-subjects condition, not a question; the factor is
            # checked against conditions.factors by
            # experiment_conditions.validate_condition_references.
            if ref_schema and str(ref_schema).startswith("condition."):
                continue
            if ref_schema and ref_schema not in self.schema_names:
                errors.append(
                    f"Schema '{schema_name}', {path}: references unknown schema '{ref_schema}'"
                )

        return errors

    def _detect_cycles(self) -> List[str]:
        """Detect circular dependencies using DFS."""
        errors = []
        visited = set()
        rec_stack = set()

        def dfs(node: str, path: List[str]) -> Optional[List[str]]:
            """DFS to detect cycles, returns cycle path if found."""
            if node in rec_stack:
                # Found a cycle
                cycle_start = path.index(node)
                return path[cycle_start:] + [node]

            if node in visited:
                return None

            visited.add(node)
            rec_stack.add(node)

            for neighbor in self.dependency_graph.get(node, set()):
                result = dfs(neighbor, path + [node])
                if result:
                    return result

            rec_stack.remove(node)
            return None

        for schema in self.dependency_graph:
            if schema not in visited:
                cycle = dfs(schema, [])
                if cycle:
                    cycle_str = " -> ".join(cycle)
                    errors.append(f"Circular dependency detected: {cycle_str}")

        return errors

    def get_schema_dependencies(self, schema_name: str) -> Set[str]:
        """Get the schemas that a given schema depends on."""
        return self.dependency_graph.get(schema_name, set())

    def get_dependents(self, schema_name: str) -> Set[str]:
        """Get schemas that depend on the given schema."""
        dependents = set()
        for schema, deps in self.dependency_graph.items():
            if schema_name in deps:
                dependents.add(schema)
        return dependents


class DisplayLogicEvaluator:
    """
    Evaluates display logic conditions at runtime.

    This class is used both server-side (Python) and provides the logic
    that's replicated in the frontend JavaScript.
    """

    @staticmethod
    def evaluate_condition(
        condition: DisplayLogicCondition,
        schema_value: Any
    ) -> bool:
        """
        Evaluate a single condition against a schema value.

        Args:
            condition: The condition to evaluate
            schema_value: Current value of the watched schema

        Returns:
            bool: Whether the condition is satisfied
        """
        operator = condition.operator
        expected = condition.value
        case_sensitive = condition.case_sensitive

        # Handle empty checks first
        if operator == "empty":
            return DisplayLogicEvaluator._is_empty(schema_value)

        if operator == "not_empty":
            return not DisplayLogicEvaluator._is_empty(schema_value)

        # For all other operators, normalize the actual value
        actual = schema_value

        # Apply case normalization for text comparisons
        if not case_sensitive and isinstance(actual, str):
            actual = actual.lower()

        # Equality operators
        if operator == "equals":
            return DisplayLogicEvaluator._check_equals(actual, expected, case_sensitive)

        if operator == "not_equals":
            return not DisplayLogicEvaluator._check_equals(actual, expected, case_sensitive)

        # Contains operators (for lists and text)
        if operator == "contains":
            return DisplayLogicEvaluator._check_contains(actual, expected, case_sensitive)

        if operator == "not_contains":
            return not DisplayLogicEvaluator._check_contains(actual, expected, case_sensitive)

        # Regex matching
        if operator == "matches":
            # Unanswered matches nothing, not even a pattern that fits ""
            # (display-logic.js agrees).
            if actual is None:
                return False
            if not isinstance(actual, str):
                actual = str(actual)
            flags = 0 if case_sensitive else re.IGNORECASE
            try:
                return bool(re.search(expected, actual, flags))
            except re.error:
                logger.warning(f"Invalid regex pattern: {expected}")
                return False

        # Numeric comparisons
        if operator in ("gt", "gte", "lt", "lte"):
            return DisplayLogicEvaluator._check_numeric(operator, actual, expected)

        # Range operators
        if operator in ("in_range", "not_in_range"):
            result = DisplayLogicEvaluator._check_range(actual, expected)
            return result if operator == "in_range" else not result

        # Length operators
        if operator in ("length_gt", "length_lt"):
            return DisplayLogicEvaluator._check_length(operator, actual, expected)

        if operator == "length_in_range":
            return DisplayLogicEvaluator._check_length_range(actual, expected)

        if operator in _COUNT_OPERATORS:
            return DisplayLogicEvaluator._check_count(operator, schema_value, expected)

        logger.warning(f"Unknown operator: {operator}")
        return False

    @staticmethod
    def _is_empty(value: Any) -> bool:
        """Check if a value is considered empty."""
        if value is None:
            return True
        if isinstance(value, str):
            return len(value.strip()) == 0
        if isinstance(value, (list, dict, set)):
            return len(value) == 0
        return False

    @staticmethod
    def _check_equals(actual: Any, expected: Any, case_sensitive: bool) -> bool:
        """Check equality, handling single values and lists."""
        # If expected is a list, check if actual matches ANY of them
        if isinstance(expected, list):
            for exp in expected:
                if DisplayLogicEvaluator._values_equal(actual, exp, case_sensitive):
                    return True
            return False

        return DisplayLogicEvaluator._values_equal(actual, expected, case_sensitive)

    @staticmethod
    def _values_equal(actual: Any, expected: Any, case_sensitive: bool) -> bool:
        """Compare two values for equality."""
        # Handle None
        if actual is None and expected is None:
            return True
        if actual is None or expected is None:
            return False
        # A multiselect's list is not equal to one option; `contains` tests
        # membership. (JS's String(["a"]) == "a" used to say otherwise.)
        if isinstance(actual, (list, tuple, set)):
            return False

        # A number in the YAML (`value: 3`) against a form value, which is
        # always a string ("3"): compare as numbers. Without this an `equals`
        # on a likert or slider never matched.
        if (isinstance(expected, (int, float)) and not isinstance(expected, bool)
                and not isinstance(actual, bool)):
            try:
                return float(actual) == float(expected)
            except (TypeError, ValueError):
                return False

        # String comparison with case sensitivity
        if isinstance(expected, str):
            actual_str = str(actual)
            if not case_sensitive:
                return actual_str.lower() == expected.lower()
            return actual_str == expected

        # Direct comparison for non-strings
        return actual == expected

    @staticmethod
    def _check_contains(actual: Any, expected: Any, case_sensitive: bool) -> bool:
        """Check if actual contains expected value(s)."""
        # If expected is a list, check if actual contains ANY of them
        if isinstance(expected, list):
            for exp in expected:
                if DisplayLogicEvaluator._value_contains(actual, exp, case_sensitive):
                    return True
            return False

        return DisplayLogicEvaluator._value_contains(actual, expected, case_sensitive)

    @staticmethod
    def _value_contains(actual: Any, expected: Any, case_sensitive: bool) -> bool:
        """Check if actual contains a single expected value."""
        # If actual is a list (multiselect), check membership
        if isinstance(actual, list):
            for item in actual:
                if DisplayLogicEvaluator._values_equal(item, expected, case_sensitive):
                    return True
            return False

        # If actual is a string, check substring
        if isinstance(actual, str):
            expected_str = str(expected)
            if not case_sensitive:
                return expected_str.lower() in actual.lower()
            return expected_str in actual

        # Fallback to equality
        return DisplayLogicEvaluator._values_equal(actual, expected, case_sensitive)

    @staticmethod
    def _check_numeric(operator: str, actual: Any, expected: Any) -> bool:
        """Check numeric comparison."""
        try:
            # Unanswered is not 0: `lt 3` on a skipped optional number must
            # not show (and require) its follow-up. The browser already reads
            # it this way (parseFloat(null) is NaN).
            if actual is None or isinstance(actual, bool):
                return False
            actual_num = float(actual)
            expected_num = float(expected)
        except (ValueError, TypeError):
            return False

        if operator == "gt":
            return actual_num > expected_num
        if operator == "gte":
            return actual_num >= expected_num
        if operator == "lt":
            return actual_num < expected_num
        if operator == "lte":
            return actual_num <= expected_num

        return False

    @staticmethod
    def _check_range(actual: Any, range_val: List) -> bool:
        """Check if actual is within range (inclusive)."""
        try:
            if actual is None or isinstance(actual, bool):
                return False
            actual_num = float(actual)
            min_val, max_val = float(range_val[0]), float(range_val[1])
        except (ValueError, TypeError, IndexError):
            return False

        return min_val <= actual_num <= max_val

    @staticmethod
    def _check_length(operator: str, actual: Any, expected: Any) -> bool:
        """Check text length comparison."""
        try:
            length = DisplayLogicEvaluator._length(actual)
            expected_len = int(expected)
        except (ValueError, TypeError):
            return False

        if operator == "length_gt":
            return length > expected_len
        if operator == "length_lt":
            return length < expected_len

        return False

    @staticmethod
    def _length(actual: Any) -> int:
        """Characters in a text answer; items in a list answer."""
        if actual is None:
            return 0
        if isinstance(actual, (list, tuple, set)):
            return len(actual)
        return len(str(actual))

    @staticmethod
    def _check_count(operator: str, actual: Any, expected: Any) -> bool:
        """Number of selected options. A single answer counts as one."""
        if DisplayLogicEvaluator._is_empty(actual):
            n = 0
        elif isinstance(actual, (list, tuple, set, dict)):
            n = len(actual)
        else:
            n = 1
        try:
            want = int(expected)
        except (TypeError, ValueError):
            return False
        if operator == "count_gt":
            return n > want
        if operator == "count_lt":
            return n < want
        return n == want

    @staticmethod
    def _check_length_range(actual: Any, range_val: List) -> bool:
        """Check if text length is within range (inclusive)."""
        try:
            length = DisplayLogicEvaluator._length(actual)
            min_len, max_len = int(range_val[0]), int(range_val[1])
        except (ValueError, TypeError, IndexError):
            return False

        return min_len <= length <= max_len

    @staticmethod
    def evaluate_rule(
        rule: DisplayLogicRule,
        annotations: Dict[str, Any]
    ) -> bool:
        """
        Evaluate a complete display logic rule.

        Args:
            rule: The DisplayLogicRule to evaluate
            annotations: Current annotations dictionary {schema_name: value}

        Returns:
            bool: Whether the schema should be visible
        """
        if not rule.conditions:
            # No conditions = always visible
            return True
        return DisplayLogicEvaluator._evaluate_items(rule.logic, rule.conditions, annotations)

    @staticmethod
    def _evaluate_items(logic: str, items: List[Any], annotations: Dict[str, Any]) -> bool:
        results = []
        for item in items:
            if isinstance(item, DisplayLogicGroup):
                if item.logic == "not":
                    results.append(not DisplayLogicEvaluator._evaluate_items(
                        "all", item.items, annotations))
                else:
                    results.append(DisplayLogicEvaluator._evaluate_items(
                        item.logic, item.items, annotations))
            else:
                results.append(DisplayLogicEvaluator.evaluate_condition(
                    item, annotations.get(item.schema)))
        if logic == "any":
            return any(results)
        return all(results)

    @staticmethod
    def evaluate_visibility(
        schema_name: str,
        display_logic: Optional[Dict],
        annotations: Dict[str, Any]
    ) -> Tuple[bool, Optional[str]]:
        """
        Evaluate whether a schema should be visible.

        Args:
            schema_name: Name of the schema being evaluated
            display_logic: The display_logic configuration (can be None)
            annotations: Current annotations dictionary

        Returns:
            Tuple of (is_visible, reason_if_hidden)
        """
        if not display_logic:
            return True, None

        try:
            rule = DisplayLogicRule.from_dict(display_logic)
            is_visible = DisplayLogicEvaluator.evaluate_rule(rule, annotations)

            if not is_visible:
                # Build reason string
                reasons = []
                for cond in rule.leaves():
                    actual_val = annotations.get(cond.schema, "<not set>")
                    reasons.append(f"{cond.schema} {cond.operator} {cond.value} (actual: {actual_val})")
                reason = f"Conditions not met ({rule.logic}): " + ", ".join(reasons)
                return False, reason

            return True, None

        except Exception as e:
            logger.error(f"Error evaluating display logic for {schema_name}: {e}")
            # Default to visible on error
            return True, None


def validate_display_logic_config(
    annotation_schemes: List[Dict[str, Any]]
) -> Tuple[bool, List[str]]:
    """
    Convenience function to validate display_logic across all annotation schemes.

    Args:
        annotation_schemes: List of annotation scheme configurations

    Returns:
        Tuple of (is_valid, list_of_errors)
    """
    validator = DisplayLogicValidator(annotation_schemes)
    return validator.validate()


def get_display_logic_dependencies(
    annotation_schemes: List[Dict[str, Any]]
) -> Dict[str, Set[str]]:
    """
    Get the dependency graph for all schemas with display_logic.

    Args:
        annotation_schemes: List of annotation scheme configurations

    Returns:
        Dictionary mapping schema names to their dependencies
    """
    validator = DisplayLogicValidator(annotation_schemes)
    return validator.dependency_graph


def flatten_phase_annotations(pages: Dict[str, Any],
                              schema_types: Dict[str, str] = None,
                              changes: List[Dict[str, Any]] = None) -> Dict[str, Any]:
    """
    Flatten a phase's stored answers into the ``{schema: comparable_value}`` shape
    that :func:`DisplayLogicEvaluator.evaluate_visibility` expects.

    Parsing lives here; the reduction lives in
    :mod:`potato.server_utils.answer_collapse`, shared with the browser's
    ``collapseRawAnnotations`` and with training grading so all three agree. Accepts
    the two on-disk shapes for ``phase_to_page_to_label_to_value[phase]``:

    - list form:  ``{page: [[{"schema": s, "name": l}, value], ...]}``
    - dict form:  ``{page: {label_obj_or_str: value}}``

    Answers from every page of the phase are merged (a phase is a single logical
    survey for conditional purposes), deduplicated by label so a question repeated
    across pages stays one answer.

    Args:
        pages: The ``{page: answers}`` mapping for one phase.
        schema_types: Optional ``{schema: annotation_type}``. Supplying it enables the
            type-aware rules — notably a multiselect collapsing to the full list of
            selected labels rather than one arbitrary member.
        changes: Optional ``annotation_changes`` records, used to resolve a
            single-select schema that legacy data left holding several values.

    Returns:
        ``{schema_name: comparable_value}``
    """
    from potato.server_utils.answer_collapse import collapse_answers
    # schema -> list of (label_name, value)
    by_schema: Dict[str, List[Tuple[str, Any]]] = {}

    def _record(schema: str, label_name: str, value: Any) -> None:
        if not schema:
            return
        by_schema.setdefault(schema, []).append((label_name or "", value))

    for _page, label_values in (pages or {}).items():
        if isinstance(label_values, list):
            for entry in label_values:
                if isinstance(entry, (list, tuple)) and len(entry) == 2:
                    label_obj, value = entry
                    if isinstance(label_obj, dict):
                        _record(label_obj.get("schema", ""), label_obj.get("name", ""), value)
                    else:
                        _record(str(label_obj), "", value)
        elif isinstance(label_values, dict):
            for label_obj, value in label_values.items():
                if hasattr(label_obj, "get_schema"):
                    _record(label_obj.get_schema(), label_obj.get_name(), value)
                else:
                    _record(str(label_obj), "", value)

    return collapse_answers(by_schema, schema_types=schema_types, changes=changes)


def compute_hidden_schemas(
    schemes: List[Dict[str, Any]],
    annotations: Dict[str, Any],
) -> Set[str]:
    """
    Return the set of schema names that are hidden by their ``display_logic`` given
    the supplied flat ``annotations`` (``{schema: comparable_value}``).

    Schemes without ``display_logic`` are always visible and never included.

    Args:
        schemes: Annotation/survey scheme dicts (may or may not have display_logic).
        annotations: Flat ``{schema: value}`` map (see :func:`flatten_phase_annotations`).

    Returns:
        Set of hidden schema names.
    """
    rules = [(s.get("name", ""), s.get("display_logic")) for s in schemes
             if isinstance(s, dict) and s.get("display_logic")]
    # A hidden question counts as unanswered, however long the chain: evaluate
    # again without the hidden answers until nothing changes. A question shown
    # when another is answered (equals, contains, not_empty, ...) therefore
    # hides with it; one shown when it is empty or not equal to something can
    # appear. Circular rules are refused at startup, so this settles within
    # len(rules) + 1 passes.
    hidden: Set[str] = set()
    for _ in range(len(rules) + 1):
        visible_answers = {k: v for k, v in annotations.items() if k not in hidden}
        nxt = {name for name, dl in rules
               if not DisplayLogicEvaluator.evaluate_visibility(name, dl, visible_answers)[0]}
        if nxt == hidden:
            break
        hidden = nxt
    return hidden
