import logging
import traceback
from dataclasses import replace
from typing import List, Tuple, Any
from odoo.addons.nexora_studio.services.generation.events.events import PipelineEvent
from odoo.addons.nexora_studio.services.generation.events.subscribers.base_subscriber import PipelineEventSubscriber

_logger = logging.getLogger(__name__)

class PipelineEventBus:
    """
    A lightweight, framework-independent event bus.
    Decouples the WebsiteGenerationPipeline from telemetry, streaming, and UI updates.
    """
    def __init__(self):
        # List of tuples: (priority, subscriber)
        self._subscribers: List[Tuple[int, PipelineEventSubscriber]] = []
        self._deferred_completion = None

    def defer_completion(self) -> None:
        """Gate terminal projections until the canonical save owner succeeds.

        Three event-type slots replace earlier correction observations. This
        is a process-local completion gate, not durable replay.
        """
        self._deferred_completion = {}

    def discard_completion(self) -> None:
        self._deferred_completion = None

    def release_completion(self, canonical_version_id) -> None:
        """Release transaction-local success; do not claim durable commit."""
        pending = self._deferred_completion or {}
        self._deferred_completion = None
        for event in pending.values():
            self.publish(replace(event, metadata={**event.metadata,
                'canonical_version_id': canonical_version_id,
                'canonical_persistence': 'transaction_local',
                'business_commit_confirmed': False,
            }))
        
    def subscribe(self, subscriber: PipelineEventSubscriber, priority: int = 50) -> None:
        """Register a subscriber with a priority (lower number = executes first)."""
        if subscriber not in [s[1] for s in self._subscribers]:
            self._subscribers.append((priority, subscriber))
            # Keep sorted by priority
            self._subscribers.sort(key=lambda x: x[0])
            _logger.debug(f"EventBus: Registered {subscriber.__class__.__name__} with priority {priority}")

    def unsubscribe(self, subscriber: PipelineEventSubscriber) -> None:
        """Remove a registered subscriber."""
        self._subscribers = [s for s in self._subscribers if s[1] != subscriber]
        _logger.debug(f"EventBus: Unregistered {subscriber.__class__.__name__}")

    def publish(self, event: PipelineEvent) -> None:
        """
        Synchronously dispatch an event to all subscribers based on priority.
        Failure of any subscriber is trapped and logged, and will NOT interrupt pipeline execution.
        """
        if self._deferred_completion is not None:
            if event.event_type == 'GenerationFailed':
                self._deferred_completion.clear()
            terminal = (event.event_type == 'GenerationCompleted' or
                (event.event_type in ('StateTransitionStarted', 'StateTransitionCompleted') and
                 (event.next_state or event.current_state) in ('DEPLOYMENT_READY', 'COMPLETED')))
            if terminal:
                self._deferred_completion[event.event_type] = event
                return
        _logger.debug(f"EventBus: Publishing {event.event_type} [{event.correlation_id}]")
        
        for priority, subscriber in self._subscribers:
            try:
                subscriber.handle(event)
            except Exception as e:
                # Standard Failure Strategy
                _logger.error(f"EventBus: Subscriber {subscriber.__class__.__name__} failed while handling {event.event_type}: {e}")
                _logger.debug(f"Subscriber Exception Traceback:\n{traceback.format_exc()}")
                # Do not retry automatically. Do not interrupt generation.
                continue
