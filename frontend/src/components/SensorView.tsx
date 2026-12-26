import { useContext, useState, useMemo } from 'react';
import { useTranslation } from '@/hooks/useTranslation';
import { WebSocketContext } from '@/contexts/WebSocketContext';
import ViewToggle from './ViewToggle';
import GraphCard from './GraphCard';
import { EntityGrid, SENSOR_GRID_CLASS } from './EntityGrid';
import { isSensorEvent, SensorState } from '../hooks/useWebSocket';
import { useSensorHistory } from '../hooks/useSensorHistory';
import { LongPressWrapper } from '@/components/ui/LongPressWrapper';
import EntityInfoCard from './entityCard/EntityInfoCard';

/** Sensor group definition with display metadata */
interface SensorGroup {
  key: string;
  label: string;
  icon: string;
  accentColor: string;
  strokeColor: string;
  fillColor: string;
  sensors: SensorState[];
}

const SYSTEM_IDS = new Set(['cpu_usage', 'memory_usage', 'disk_usage']);

/**
 * Classify a sensor into a group key based on its ID and properties.
 *
 * Groups:
 *  - adc: ADC analog sensors
 *  - board: Board sensors (INA219 power monitor + temperature sensors)
 *  - system: CPU/Memory/Disk usage
 *  - other: Everything else
 */
function classifySensor(sensor: SensorState): string {
  const idLower = sensor.id.toLowerCase();

  if (idLower.startsWith('adc') || idLower.includes('_adc')) return 'adc';
  if (idLower.includes('ina219') || idLower.includes('ina_219') || idLower.includes('ina226') || idLower.includes('ina_226')) return 'board';
  if (SYSTEM_IDS.has(idLower)) return 'system';
  if (
    sensor.unit === '°C' ||
    idLower.includes('temperature') ||
    idLower.includes('temp')
  )
    return 'board';
  return 'other';
}

/** Group metadata (order matters — determines display order) */
const GROUP_META: Record<string, { icon: string; accentColor: string; strokeColor: string; fillColor: string }> = {
  adc:    { icon: '⚡', accentColor: 'border-amber-500',   strokeColor: '#f59e0b', fillColor: 'rgba(245, 158, 11, 0.10)' },
  board:  { icon: '🔌', accentColor: 'border-blue-500',    strokeColor: '#3b82f6', fillColor: 'rgba(59, 130, 246, 0.10)' },
  system: { icon: '🖥️', accentColor: 'border-violet-500',  strokeColor: '#8b5cf6', fillColor: 'rgba(139, 92, 246, 0.10)' },
  other:  { icon: '📊', accentColor: 'border-emerald-500', strokeColor: '#10b981', fillColor: 'rgba(16, 185, 129, 0.10)' },
};

/** Display order for groups */
const GROUP_ORDER = ['adc', 'board', 'system', 'other'];

export default function SensorView() {
  const { t } = useTranslation();
  const { sensors, modbus_devices, alarms } = useContext(WebSocketContext);
  const alarmSensor = alarms.find((alarm) => alarm.id === 'overheat_alert')?.sensor_id;
  const [isGrid, setIsGrid] = useState(() => {
    const saved = localStorage.getItem('sensorViewMode');
    return saved ? saved === 'grid' : true;
  });

  // Extract non-modbus sensors
  const validSensors = useMemo(
    () => {
      const modbusIds = new Set(modbus_devices.map(md => md.entity_id));
      return sensors
        .filter(isSensorEvent)
        .filter(e => !modbusIds.has(e.entity_id))
        .map(e => e.state);
    },
    [sensors, modbus_devices]
  );

  // Track history for sparkline charts
  const historyMap = useSensorHistory(validSensors);

  // Group sensors by category
  const sensorGroups = useMemo<SensorGroup[]>(() => {
    const buckets: Record<string, SensorState[]> = {};

    for (const sensor of validSensors) {
      const group = classifySensor(sensor);
      if (!buckets[group]) buckets[group] = [];
      buckets[group].push(sensor);
    }

    return GROUP_ORDER
      .filter(key => buckets[key]?.length)
      .map(key => {
        const meta = GROUP_META[key];
        return {
          key,
          label: t(`sensors.groups.${key}`) || key,
          icon: meta.icon,
          accentColor: meta.accentColor,
          strokeColor: meta.strokeColor,
          fillColor: meta.fillColor,
          sensors: buckets[key],
        };
      });
  }, [validSensors, t]);

  // Long-press card: the sensor with room for its graph. No event list — a
  // value that changes every few seconds says more as a line than as rows —
  // and no menu, because a sensor has neither MQTT commands nor one settings
  // section to send it to.
  const [card, setCard] = useState<{ open: boolean; id: string | null }>({ open: false, id: null });
  const cardSensor = card.id ? validSensors.find(s => s.id === card.id) : undefined;
  const cardGroup = cardSensor ? sensorGroups.find(g => g.sensors.some(s => s.id === cardSensor.id)) : undefined;

  const handleViewToggle = (gridView: boolean) => {
    setIsGrid(gridView);
    localStorage.setItem('sensorViewMode', gridView ? 'grid' : 'list');
  };

  return (
    <div className="container mx-auto p-4">
      {/* No panel around the list: the page is a tinted field and the
          entities are the cards on it. */}
      <div>
        <div className="flex flex-col gap-2">
          <div className="flex justify-between items-center mb-4">
            <h2 className="text-xl font-bold tracking-tight">{t('sensors.view_title')}</h2>
            <ViewToggle isGrid={isGrid} onToggle={handleViewToggle} />
          </div>

          {validSensors.length === 0 ? (
            <div className="text-center py-8 text-base-content/60">
              {t('sensors.no_sensors')}
            </div>
          ) : (
            <>
              {sensorGroups.map(group => (
                <section key={group.key}>
                  <EntityGrid
                    isGrid={isGrid}
                    gridClassName={SENSOR_GRID_CLASS}
                    title={
                      <>
                        <span>{group.icon}</span>
                        {group.label}
                        <span className="text-xs font-normal text-base-content/50">
                          ({group.sensors.length})
                        </span>
                      </>
                    }
                  >
                    {group.sensors.map(sensor => (
                      <LongPressWrapper
                        key={sensor.id}
                        className={isGrid ? 'h-full' : undefined}
                        onLongPress={() => setCard({ open: true, id: sensor.id })}
                      >
                      <GraphCard
                        id={sensor.id}
                        name={sensor.name}
                        value={sensor.state}
                        unit={sensor.unit}
                        timestamp={sensor.timestamp}
                        historyPoints={historyMap.get(sensor.id) || []}
                        isGrid={isGrid}
                        accentColor={group.accentColor}
                        strokeColor={group.strokeColor}
                        fillColor={group.fillColor}
                        attributes={sensor.attributes}
                        alarm={sensor.id === alarmSensor}
                      />
                      </LongPressWrapper>
                    ))}
                  </EntityGrid>
                </section>
              ))}
            </>
          )}
        </div>
      </div>

      {cardSensor && (
        <EntityInfoCard
          open={card.open}
          onOpenChange={(open) => !open && setCard(prev => ({ ...prev, open: false }))}
          icon={<span>{cardGroup?.icon ?? '📊'}</span>}
          title={cardSensor.name}
          subtitle={cardSensor.id}
          maxWidthClass="sm:max-w-xl"
        >
          <GraphCard
            id={cardSensor.id}
            name={t('entity_card.current_value')}
            value={cardSensor.state}
            unit={cardSensor.unit}
            timestamp={cardSensor.timestamp}
            historyPoints={historyMap.get(cardSensor.id) || []}
            isGrid
            accentColor={cardGroup?.accentColor}
            strokeColor={cardGroup?.strokeColor}
            fillColor={cardGroup?.fillColor}
            attributes={cardSensor.attributes}
            alarm={cardSensor.id === alarmSensor}
          />
        </EntityInfoCard>
      )}
    </div>
  );
}
