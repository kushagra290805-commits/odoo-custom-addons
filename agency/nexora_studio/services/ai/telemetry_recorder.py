# -*- coding: utf-8 -*-
"""
Telemetry Recorder

Central event-driven telemetry pipeline for all AI executions.
Handles recording to execution history, cost ledger, provider metrics, and runtime events.
"""
from odoo import models, api, fields
import logging

_logger = logging.getLogger(__name__)

class TelemetryRecorder(models.AbstractModel):
    _name = 'nexora.telemetry_recorder'
    _description = 'AI Telemetry & Metrics Recorder'

    @api.model
    def record(self, ctx, result, execution_time, start_ts=None):
        """
        Record all telemetry for an AI execution.
        :param ctx: AIExecutionContext
        :param result: dict containing provider response and token usage
        :param execution_time: duration in seconds
        :param start_ts: optional timestamp of start time
        """
        if not start_ts:
            start_ts = fields.Datetime.now()
        
        end_ts = fields.Datetime.now()
        
        provider = result.get('provider') or ctx.provider
        if provider == 'generic_openai' and ctx.provider:
            provider = ctx.provider
        model = result.get('model') or ctx.model
        reported_model = result.get('reported_model') or None
        
        raw_prompt = result.get('prompt_tokens')
        raw_completion = result.get('completion_tokens')
        raw_total = result.get('total_tokens') if result.get('total_tokens') is not None else result.get('token_usage')
        
        usage_source = result.get('usage_source') or (
            'provider_reported' if (raw_prompt is not None or raw_completion is not None or raw_total is not None) else 'unavailable'
        )
        has_usage = (usage_source != 'unavailable') and (raw_prompt is not None or raw_completion is not None or raw_total is not None)
        
        prompt_tokens = int(raw_prompt) if (has_usage and raw_prompt is not None) else 0
        completion_tokens = int(raw_completion) if (has_usage and raw_completion is not None) else 0
        total_tokens = int(raw_total if raw_total is not None else (prompt_tokens + completion_tokens)) if has_usage else 0
        
        status = 'failed' if result.get('error') else 'success'
        error_msg = result.get('error') or ''
        failure_cls = result.get('failure_classification') or ('PROVIDER_ERROR' if status == 'failed' else False)
        actual_retries = int(result.get('retry_count', 0) or 0)
        
        # 1. Lookup Cost (prefer provider-reported cost if > 0, else compute from catalog USD/1k pricing)
        provider_reported_cost = float(result.get('cost') or 0.0)
        cost = 0.0
        cost_source = 'untracked'
        catalog_model = self.env['nexora.ai_model_catalog'].sudo().search([
            ('provider', '=', provider),
            ('model_id', '=', model)
        ], limit=1)
        if status == 'failed' and not has_usage:
            cost = 0.0
            cost_source = 'untracked'
        elif provider_reported_cost > 0.0:
            cost = provider_reported_cost
            cost_source = 'provider_reported'
        elif has_usage and catalog_model and (catalog_model.price_prompt > 0.0 or catalog_model.price_completion > 0.0):
            if raw_prompt is not None and raw_completion is not None:
                cost = (prompt_tokens / 1000.0 * catalog_model.price_prompt) + \
                       (completion_tokens / 1000.0 * catalog_model.price_completion)
                cost_source = 'catalog_estimated'
            elif total_tokens > 0:
                cost = (total_tokens / 1000.0 * catalog_model.price_prompt)
                cost_source = 'catalog_estimated_total_only'
        elif catalog_model and catalog_model.is_free:
            cost = 0.0
            cost_source = 'free_tier'

        result['cost'] = round(cost, 6) if cost_source != 'untracked' else None
        result['cost_source'] = cost_source

        corr = ctx.correlation_metadata if getattr(ctx, 'correlation_metadata', None) else {}
        execution_role = corr.get('execution_role') or (
            'supervisor' if getattr(ctx, 'capability', '') in ('supervisor_prepare', 'supervisor_evaluate') else 'executor'
        )
        requested_model = corr.get('requested_model') or getattr(ctx, 'model', '') or model
        is_confirmed = False  # Reported metadata cannot independently establish model identity

        # 2. Write to Execution History
        history_vals = {
            'execution_id': ctx.execution_id,
            'request_id': ctx.request_id,
            'job_id': ctx.job_id if ctx.job_id else False,
            'workspace_id': corr.get('workspace_id') if corr else False,
            'project_id': ctx.project_id if ctx.project_id else False,
            'builder_session_id': ctx.builder_session_id if ctx.builder_session_id else False,
            'provider': provider,
            'model': model,
            'requested_model': requested_model,
            'resolved_model': model,
            'reported_model': reported_model or False,
            'usage_source': usage_source,
            'latency': execution_time,
            'retry_count': actual_retries,
            'status': status,
            'failure_classification': failure_cls,
            'error_message': error_msg,
            'cost': round(cost, 6) if cost_source != 'untracked' else 0.0,
            'token_usage': total_tokens if has_usage else 0,
            'prompt_tokens': prompt_tokens if has_usage else 0,
            'completion_tokens': completion_tokens if has_usage else 0,
            'execution_type': corr.get('execution_type', 'chat') if corr else 'chat',
            'is_streaming': corr.get('is_streaming', False) if corr else False,
            'cache_hit': corr.get('cache_hit', False) if corr else False,
            'started_at': start_ts,
            'finished_at': end_ts,
        }
        
        import json
        import dataclasses
        trace_dict = {}
        if hasattr(ctx, 'resolution_trace') and ctx.resolution_trace:
            try:
                trace_dict = dataclasses.asdict(ctx.resolution_trace)
            except Exception:
                trace_dict = {}
        trace_dict.update({
            'execution_role': execution_role,
            'task_type': corr.get('task_type') or getattr(ctx, 'capability', ''),
            'requested_model': requested_model,
            'selected_model': model,
            'reported_model': reported_model,
            'is_confirmed': is_confirmed,
            'usage_source': usage_source,
            'cost_source': cost_source,
            'finish_reason': result.get('finish_reason'),
            'has_usage': has_usage,
            'provider_response_id': result.get('provider_response_id'),
            'provider_usage': {'prompt_tokens': raw_prompt, 'completion_tokens': raw_completion, 'total_tokens': raw_total},
            'token_availability': {'prompt_tokens': raw_prompt is not None, 'completion_tokens': raw_completion is not None, 'total_tokens': raw_total is not None or (raw_prompt is not None and raw_completion is not None)},
        })
        history_vals['resolution_trace'] = json.dumps(trace_dict)
            
        history = self.env['nexora.ai_execution_history'].sudo().create(history_vals)
        
        # 3. Write to Cost Ledger
        if cost > 0:
            self.env['nexora.provider.cost_ledger'].sudo().create({
                'session_uuid': str(ctx.builder_session_id) if ctx.builder_session_id else '',
                'provider_id': provider,
                'usd_cost': cost,
                'units_consumed': total_tokens,
                'unit_type': 'tokens',
                'timestamp': end_ts,
            })
            
        # 4. Update Metrics Aggregation
        today = fields.Date.context_today(self)
        from datetime import datetime, time
        today_start = datetime.combine(today, time.min)
        today_end = datetime.combine(today, time.max)
        
        metric = self.env['nexora.provider.metrics_aggregation'].sudo().search([
            ('provider_id', '=', provider),
            ('window_start', '>=', today_start),
            ('window_end', '<=', today_end)
        ], limit=1)
        
        if not metric:
            metric = self.env['nexora.provider.metrics_aggregation'].sudo().create({
                'provider_id': provider,
                'window_start': today_start,
                'window_end': today_end,
                'request_count': 0,
                'success_count': 0,
                'error_count': 0,
                'avg_latency_ms': 0.0,
                'total_tokens_consumed': 0,
            })
            
        # Compute rolling averages
        new_count = metric.request_count + 1
        new_success = metric.success_count + (1 if status == 'success' else 0)
        new_error = metric.error_count + (1 if status == 'failed' else 0)
        
        exec_ms = execution_time * 1000
        new_avg = ((metric.avg_latency_ms * metric.request_count) + exec_ms) / new_count
        
        metric.sudo().write({
            'request_count': new_count,
            'success_count': new_success,
            'error_count': new_error,
            'avg_latency_ms': new_avg,
            'total_tokens_consumed': metric.total_tokens_consumed + total_tokens,
        })
        
        # 5. Emit Runtime Events
        event_type = 'ai.execution.completed' if status == 'success' else 'ai.execution.failed'
        
        event_vals = {
            'runtime_type': 'ai_provider',
            'event_type': event_type,
            'timestamp': end_ts,
            'message': f"Execution {status} on {provider}/{model}. Tokens: {total_tokens}, Latency: {exec_ms:.0f}ms",
            'generation_job_id': ctx.job_id if ctx.job_id else False,
            'builder_session_id': ctx.builder_session_id if ctx.builder_session_id else False,
        }
        self.env['nexora.runtime_event'].sudo().create(event_vals)
        
        return history
