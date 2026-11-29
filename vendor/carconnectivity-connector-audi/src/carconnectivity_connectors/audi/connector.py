"""Audi connector guard excerpts retained for offline regression tests.

The test harness supplies the upstream framework objects. The standalone
Audi runtime uses audi_campermode.backend.
"""
from __future__ import annotations


class Connector:
    def set_switch_only_backend(self, vin, backend):
        """Bind a pure-switch backend for the selected VIN."""
        if vin not in self._switch_only_vins:
            raise ValueError("vehicle is not configured for switch-only mode")
        self._switch_only_backends[vin] = backend

    def _is_switch_only_vin(self, vin):
        return vin in getattr(self, "_switch_only_vins", ())

    def _send_switch_only(self, vin, arguments):
        if set(arguments) != {"command"}:
            raise CommandError("Detailed climate settings are prohibited in switch-only mode")
        command = arguments["command"]
        if command == ClimatizationStartStopCommand.Command.START:
            action = "start"
        elif command == ClimatizationStartStopCommand.Command.STOP:
            action = "stop"
        else:
            raise CommandError("Unsupported switch-only command")
        backend = getattr(self, "_switch_only_backends", {}).get(vin)
        if backend is None:
            raise CommandError("Bounded switch-only backend has not been attached")
        try:
            backend.request(action)
        except Exception:
            raise CommandError("Switch-only request failed; inspect sanitized backend status") from None
        # Request acceptance is not execution confirmation. The new controller
        # separately requires fresh provider telemetry for each STOP and START.
        return arguments

    def __on_air_conditioning_settings_change(self, attribute: GenericAttribute, value: Any) -> Any:
        """
        Callback for the climatization setting change.
        """
        if (
            attribute.parent is None
            or not isinstance(attribute.parent, AudiClimatization.Settings)
            or attribute.parent.parent is None
            or attribute.parent.parent.parent is None
            or not isinstance(attribute.parent.parent.parent, AudiVehicle)
        ):
            raise SetterError("Object hierarchy is not as expected")
        vehicle: AudiVehicle = attribute.parent.parent.parent
        vin: Optional[str] = vehicle.vin.value
        if vin is None:
            raise SetterError("VIN in object hierarchy missing")
        if self._is_switch_only_vin(vin):
            raise SetterError("Detailed climate settings are prohibited in switch-only mode")
        raise SetterError("Legacy vehicle operation removed")

    def __on_air_conditioning_start_stop(
        self, start_stop_command: ClimatizationStartStopCommand, command_arguments: Union[str, Dict[str, Any]]
    ) -> Union[str, Dict[str, Any]]:
        if (
            start_stop_command.parent is None
            or start_stop_command.parent.parent is None
            or start_stop_command.parent.parent.parent is None
            or not isinstance(start_stop_command.parent.parent.parent, AudiVehicle)
        ):
            raise CommandError("Object hierarchy is not as expected")
        if not isinstance(command_arguments, dict):
            raise CommandError("Command arguments are not a dictionary")
        vehicle: AudiVehicle = start_stop_command.parent.parent.parent
        vin: Optional[str] = vehicle.vin.value
        if vin is None:
            raise CommandError("VIN in object hierarchy missing")
        if "command" not in command_arguments:
            raise CommandError("Command argument missing")
        if self._is_switch_only_vin(vin):
            return self._send_switch_only(vin, command_arguments)
        raise CommandError("Legacy vehicle operation removed")

    def __on_window_heating_start_stop(
        self, start_stop_command: WindowHeatingStartStopCommand, command_arguments: Union[str, Dict[str, Any]]
    ) -> Union[str, Dict[str, Any]]:
        if (
            start_stop_command.parent is None
            or start_stop_command.parent.parent is None
            or start_stop_command.parent.parent.parent is None
            or not isinstance(start_stop_command.parent.parent.parent, AudiVehicle)
        ):
            raise CommandError("Object hierarchy is not as expected")
        if not isinstance(command_arguments, dict):
            raise CommandError("Command arguments are not a dictionary")
        vehicle: AudiVehicle = start_stop_command.parent.parent.parent
        vin: Optional[str] = vehicle.vin.value
        if vin is None:
            raise CommandError("VIN in object hierarchy missing")
        if self._is_switch_only_vin(vin):
            raise CommandError("Window heating is prohibited in switch-only mode")
        raise CommandError("Legacy vehicle operation removed")
