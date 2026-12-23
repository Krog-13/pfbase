from datetime import datetime, time, timedelta

from django.conf import settings
from django.utils import timezone

from pfbase.dictionary.models import Elements
from pfbase.system.models import ListValues, Organization
from .common import STOCK_FILTER_KEYS, STOCK_LABEL, STOCK_HEADER_KEYS
from .models import Records

from ..system import models as stm_models

from django.db.models import Exists, OuterRef, Prefetch, Subquery
from .models.indicators import DcmIndicators
from .models.rivalues import RecordIndicatorValues
from .models.rhistory import RecordHistory
from .common import record_field


class RecordService:
    def __init__(self, filters=dict(), params=None, header=True):
        self.filters = filters
        self.params = params
        self.document_code = filters.get("document_code")
        self.indicators_code = filters.get("indicators_code")
        self.stock_filters = {}
        self.stock_headers = []
        self.indicator_filters = {}
        self.indicators_code_list = []
        self.header = header

    def set_params(self):
        stock_filters = {}
        indicator_filters = {}
        for key, value in self.params.items():
            if not key.isupper():
                continue
            destination = stock_filters if key in STOCK_FILTER_KEYS else indicator_filters
            destination[key] = value
        self.stock_filters = stock_filters
        self.indicator_filters = indicator_filters

    def register_records(self, qs):
        """Preparation records"""
        self.set_params()
        self.indicators_code_list = self.resolve_indicator_codes()
        records = self.prefetch_records(qs, self.indicators_code_list)
        if self.stock_filters:
            records = self.filter_by_stock(records)
        if self.indicator_filters:
            records = self.filter_by_indicator(records)
        return records

    def filter_by_stock(self, records):
        """Apply filters for built-in record fields."""
        for key, raw_value in self.stock_filters.items():
            value = raw_value.strip()
            if not value:
                continue
            if key == "NUMBER":
                records = records.filter(number__icontains=value)
            elif key == "CODE":
                records = records.filter(document__code=value)
            elif key in {"CREATED_AT", "DATE"}:
                dates = [part.strip() for part in value.split(",")]
                field = "created_at" if key == "CREATED_AT" else "date"
                if len(dates) == 2:
                    records = records.filter(**{f"{field}__date__range": dates})
                else:
                    records = records.filter(**{f"{field}__date": dates[0]})
            elif key == "AUTHOR_ID":
                author_id = int(value)
                records = records.filter(author_id=author_id)
            elif key == "ORGANIZATION_ID":
                organization_ids = [int(item.strip()) for item in value.split(",")]
                records = records.filter(organization_id__in=organization_ids)
            elif key == "STATUS_ID":
                records = records.filter(current_status_id=int(value))
            elif key == "ORDER_ID":
                records = records.filter(id__gt=int(value))
        return records

    def filter_by_indicator(self, records):
        """Filter records by indicator code without multiplying joined rows."""
        # ToDo not filters Datetime, Time and range it
        indicators = DcmIndicators.objects.filter(
            document__code=self.document_code,
            code__in=self.indicator_filters,
        ).only("id", "code", "type_value", "is_multiple")
        indicators_by_code = {indicator.code: indicator for indicator in indicators}

        for code, raw_value in self.indicator_filters.items():
            indicator = indicators_by_code.get(code)
            field = record_field(indicator)
            if not field or not raw_value:
                continue
            value = self._coerce_value(indicator, raw_value)
            if indicator.type_value == "date" and not indicator.is_multiple:
                start, end = self._date_bounds(value)
                matching_values = RecordIndicatorValues.objects.filter(
                    record_id=OuterRef("pk"), indicator_id=indicator.pk,
                    **{f"{field}__gte": start, f"{field}__lt": end})
                records = records.filter(Exists(matching_values))
                continue
            lookup = self._define_lookup(indicator, value)
            matching_values = RecordIndicatorValues.objects.filter(
                record_id=OuterRef("pk"), indicator_id=indicator.pk,
                **{f"{field}__{lookup}": value})
            records = records.filter(Exists(matching_values))
        return records

    @staticmethod
    def _date_bounds(value):
        """Inclusive local calendar dates as a half-open datetime interval."""
        dates = value if isinstance(value, list) else [value]
        if len(dates) not in (1, 2):
            raise ValueError("Expected a date or two comma-separated dates")
        start_date = datetime.strptime(dates[0].strip(), "%Y-%m-%d").date()
        end_date = datetime.strptime(dates[-1].strip(), "%Y-%m-%d").date()
        start = datetime.combine(start_date, time.min)
        end = datetime.combine(end_date + timedelta(days=1), time.min)
        if settings.USE_TZ:
            start = timezone.make_aware(start)
            end = timezone.make_aware(end)
        return start, end

    @staticmethod
    def _define_lookup(indicator, value):
        lookup = "exact"
        if indicator.type_value == "date":
            if isinstance(value, list):
                lookup = "date__range"
        elif indicator.is_multiple:
            lookup = "overlap"
        elif indicator.type_value in ("str", "text"):
            lookup = "icontains"
        return lookup

    @staticmethod
    def _coerce_value(indicator, value):
        """Parse query-string values using the model field's conversion rules."""
        if indicator.is_multiple:
            return [value]
        if indicator.type_value == "bool":
            if value not in {"true", "false", "1", "0"}:
                raise ValueError
            return value in {"true", "1"}
        if indicator.type_value in ("date", "datetime"):
            if value.count(","):
                return value.split(",")
        return value

    def resolve_indicator_codes(self):
        """Separate stock headers and return requested indicators, defaulting to all."""
        out = []
        indicator_codes = self.indicators_code
        if indicator_codes:
            indicator_codes = self.indicators_code[0].split(",")
            for code in indicator_codes:
                if code in STOCK_HEADER_KEYS:
                    self.stock_headers.append(code)
                else:
                    out.append(code)
            return out
        return list(
            DcmIndicators.objects.filter(document__code=self.document_code)
            .order_by("index_sort", "id")
            .values_list("code", flat=True))

    def prefetch_records(self, qs, indicator_codes):
        """Build the records queryset, prefetch requested values, and apply filters."""
        indicator_ids = list(
            DcmIndicators.objects.filter(
                document__code=self.document_code,
                code__in=indicator_codes,
            ).values_list("id", flat=True))
        # ToDo query time check
        values_queryset = RecordIndicatorValues.objects.filter(
            indicator_id__in=indicator_ids
        ).select_related("indicator")
        latest_history = RecordHistory.objects.filter(
            record_id=OuterRef("pk")
        ).order_by("-created_at", "-id")
        records = qs.filter(
            document__code=self.document_code,
        ).select_related("author").prefetch_related(
            Prefetch("record_values", queryset=values_queryset, to_attr="prefetched_values"),
        ).annotate(
            current_status_id=Subquery(latest_history.values("status_id")[:1]),
            current_status_at=Subquery(latest_history.values("created_at")[:1]))
        return records

    @staticmethod
    def prefetch_row(qs, pk):
        return qs.select_related(
            "document", "author", "organization", "parent"
        ).prefetch_related(
            "record_values__indicator",
            Prefetch(
                "history",
                queryset=RecordHistory.objects.select_related("status").order_by("-created_at", "-id"),
                to_attr="prefetched_history",
            ),
        ).filter(pk=pk).first()

    def build_records_table(self, queryset):
        """Build a localized header and a page of record rows."""
        try:
            ts = TableService(queryset)
            table = ts.construction_table(self.document_code,
                                          self.indicators_code_list,
                                          self.stock_headers,
                                          self.header)
            return table
        except ValueError:
            return {"message": "Error by build table"}

    def build_record_row(self, record):
        """Build a localized header and a page of record rows."""
        try:
            ts = TableService(record)
            row = ts.construction_row()
            return row
        except ValueError:
            return {"message": "Error by build table"}

class TableService:
    def __init__(self, queryset):
        self.queryset = queryset
        self.lang = "ru"

    def construction_table(self, dcm_code, idc_code, stock_headers, header):
        if header:
            header = self.set_header(dcm_code, idc_code, stock_headers)
        body = self.set_body(idc_code)
        return {"header": header, "body": body}

    def construction_row(self):
        body = self.set_body_row()
        return body

    def set_body_row(self):
        record = self.queryset
        history_items = getattr(record, "prefetched_history", None)
        history = history_items[0] if history_items else None
        status_value = history.status if history else None
        organization = record.organization

        return {
            "id": record.pk,
            "number": record.number,
            "date": self._format_local_datetime(record.date),
            "active": record.active,
            "document": record.document_id,
            "code": record.document.code if record.document else None,
            "parent": record.parent_id,
            "author_id": record.author_id,
            "organization": record.organization_id,
            "is_deleted": record.is_deleted,
            "indicator_value": [
                self.serialize_indicator_value(value)
                for value in record.record_values.all()
            ],
            "status": status_value.short_name if status_value else None,
            "status_info": {
                "code": status_value.code if status_value else None,
                "comment": history.comment,
            } if history else None,
            "children": record.children.exists(),
            "organization_detail": {
                "id": record.organization_id,
                "short_name": organization.short_name if organization else None,
            },
        }

    @classmethod
    def serialize_indicator_value(cls, value):
        indicator = value.indicator
        kind = indicator.type_value
        reference_types = {"dct", "list", "dcm", "user", "org"}
        if indicator.is_multiple:
            serialized_value = (
                value.value_array_int if kind in reference_types else value.value_array_str
            )
        elif kind in reference_types:
            short_name = Elements.objects.values_list("short_name", flat=True).get(
                id=value.value_reference)
            serialized_value = short_name
        else:
            serialized_value = cls.serialize_value(value)

        return {
            "id": value.pk,
            "short_name": indicator.short_name,
            "full_name": indicator.full_name,
            "code": indicator.code,
            "type_value": kind,
            "type_extend": indicator.type_extend,
            "is_multiple": indicator.is_multiple,
            "value_reference": value.value_reference,
            "value_array_int": value.value_array_int,
            "value_array_str": value.value_array_str,
            "value": serialized_value,
        }

    def set_header(self, dcm_code, idc_code, stock_headers):
        indicators_by_code = {
            indicator["code"]: {
                "code": indicator["code"],
                "label": indicator["short_name"] or {},
                "type": indicator["type_value"],
                "is_multiple": indicator["is_multiple"],
            }
            for indicator in DcmIndicators.objects.filter(
                document__code=dcm_code, code__in=idc_code
            ).values("code", "short_name", "type_value", "is_multiple")
        }
        header = [indicators_by_code[code].copy() for code in idc_code]
        header.extend(
            {
                "code": code.lower(),
                "label": STOCK_LABEL[code],
                "type": None,
                "is_multiple": None,
            }
            for code in stock_headers
        )
        return header

    def set_body(self, idc_code):
        references = self._load_references(idc_code)
        status_ids = {
            record.current_status_id
            for record in self.queryset
            if record.current_status_id is not None
        }
        statuses = {
            item.id: item
            for item in stm_models.ListValues.objects.filter(id__in=status_ids).only(
                "id", "code", "short_name")}
        body = []
        for record in self.queryset:
            values_by_code = {
                value.indicator.code: value
                for value in record.prefetched_values}
            values = {
                code: self.serialize_value(values_by_code.get(code), references)
                for code in idc_code}
            current_status = statuses.get(record.current_status_id)
            status = None
            if current_status:
                status = {
                    "name": current_status.short_name,
                    "code": current_status.code,
                    "created_at": record.current_status_at}
            author_name = " ".join(
                part for part in (record.author.first_name, record.author.last_name) if part
            ) or record.author.username
            body.append({
                "id": record.id,
                "number": record.number,
                "date": self._format_local_datetime(record.date),
                "created_at": self._format_local_datetime(record.created_at),
                "updated_at": self._format_local_datetime(record.updated_at),
                "author": author_name,
                "status": status,
                "values": values})
        return body

    def _load_references(self, idc_code):
        """Load each reference kind once rather than querying for every cell."""
        reference_fields = {
            "dct": (Elements, "short_name"),
            "dcm": (Records, "number"),
            "list": (ListValues, "short_name"),
            "org": (Organization, "short_name"),
        }
        ids_by_kind = {kind: set() for kind in reference_fields}
        requested_codes = set(idc_code)
        for record in self.queryset:
            for value in record.prefetched_values:
                indicator = value.indicator
                if (indicator.code in requested_codes and not indicator.is_multiple
                        and indicator.type_value in ids_by_kind
                        and value.value_reference is not None):
                    ids_by_kind[indicator.type_value].add(value.value_reference)
        return {
            kind: dict(model.objects.filter(pk__in=ids_by_kind[kind]).values_list("pk", field))
            if ids_by_kind[kind] else {}
            for kind, (model, field) in reference_fields.items()
        }

    @staticmethod
    def _format_local_datetime(value):
        if not value:
            return None
        if timezone.is_aware(value):
            value = timezone.localtime(value)
        return value.strftime("%Y-%m-%d %H:%M")

    @staticmethod
    def serialize_value(value, references=None):
        if not value:
            return None
        kind = value.indicator.type_value
        if value.indicator.is_multiple:
            if kind in ("dct", "dcm", "list", "user", "org", "list_integers", "list_string"):
                return value.value_array_int
            return value.value_array_str
        if references is not None and kind in references:
            names = references[kind]
            reference_id = value.value_reference
            if kind == "dct":
                name = names.get(reference_id)
                return name if name is not None else {"ru": "", "kk": "", "en": ""}
            if kind == "org":
                return names.get(reference_id)
            if reference_id not in names:
                model = Records if kind == "dcm" else ListValues
                raise model.DoesNotExist(f"{model.__name__} matching query does not exist.")
            return names[reference_id]
        if kind == "dct":
            short_name = (
                Elements.objects
                .filter(id=value.value_reference)
                .values_list("short_name", flat=True)
                .first()
            )
            return short_name if short_name is not None else {"ru": "", "kk": "", "en": ""}
        elif kind == "dcm":
            short_name = Records.objects.values_list("number", flat=True).get(
                id=value.value_reference)
            return short_name
        elif kind == "list":
            short_name = ListValues.objects.values_list("short_name", flat=True).get(
                id=value.value_reference)
            return short_name
        elif kind == "org":
            short_name = Organization.objects.values_list("short_name", flat=True).filter(
                id=value.value_reference).first()
            return short_name

        if kind in ("datetime", "date", "time"):
            date_value = value.value_datetime
            if date_value is None:
                return None
            if timezone.is_aware(date_value):
                date_value = timezone.localtime(date_value)
            formats = {
                "datetime": "%Y-%m-%d %H:%M",
                "date": "%Y-%m-%d",
                "time": "%H:%M",
            }
            return date_value.strftime(formats[kind])

        field_by_type = {
            "str": "value_str", "file": "value_str", "int": "value_int",
            "float": "value_float", "bool": "value_bool", "text": "value_text",
            "json": "value_json",
            "list_integers": "value_array_int", "list_strings": "value_array_str",
        }
        field = field_by_type.get(kind)
        return getattr(value, field) if field else None


