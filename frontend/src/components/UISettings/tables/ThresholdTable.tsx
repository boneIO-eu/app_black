import React from 'react';
import { useTranslation } from '../../../hooks/useTranslation';
import TableActions from './TableActions';
import MobileCard from './MobileCard';
import { Table, Td, Tr, Th, Thead, Tbody } from '@/components/ui/table';

export interface ThresholdEntry {
  id?: string;
  name?: string;
  sensor_id?: string;
  above?: number | null;
  below?: number | null;
  hysteresis?: number | null;
  actions?: { pressed?: unknown[]; released?: unknown[] };
}

interface ThresholdTableProps {
  items: ThresholdEntry[];
  onEdit: (index: number) => void;
  onDelete: (index: number) => void;
}

const isSet = (v: number | null | undefined): v is number => v !== null && v !== undefined;

/** When the threshold counts as crossed: above, below, or between both. */
export function conditionText(item: ThresholdEntry): string {
  const { above, below, hysteresis } = item;
  const bound = isSet(above) && isSet(below) ? `${above} … ${below}`
    : isSet(above) ? `> ${above}`
    : isSet(below) ? `< ${below}`
    : '-';
  return hysteresis ? `${bound} (± ${hysteresis})` : bound;
}

const ThresholdTable: React.FC<ThresholdTableProps> = ({ items, onEdit, onDelete }) => {
  const { t } = useTranslation();

  const actionBadges = (item: ThresholdEntry) => {
    const edges = (['pressed', 'released'] as const).filter((e) => (item.actions?.[e] || []).length > 0);
    if (edges.length === 0) return <span className="text-base-content/50 text-xs">{t('threshold.no_actions')}</span>;
    return (
      <div className="flex flex-wrap gap-1">
        {edges.map((e) => (
          <span key={e} className="badge badge-info badge-sm">{`${t(`threshold.${e}`)}: ${item.actions![e]!.length}`}</span>
        ))}
      </div>
    );
  };

  return (
    <div className="space-y-2">
      <div className="sm:hidden space-y-2">
        {items.map((item, index) => (
          <MobileCard
            key={index}
            title={item.name || item.id || ''}
            subtitle={item.id}
            onEdit={() => onEdit(index)}
            onDelete={() => onDelete(index)}
            fields={[
              { label: t('threshold.sensor'), value: item.sensor_id },
              { label: t('threshold.condition'), value: conditionText(item) },
              { label: t('outputs.actions'), value: actionBadges(item) },
            ]}
          />
        ))}
      </div>

      <div className="hidden sm:block overflow-x-auto">
        <Table className="table table-zebra w-full">
          <Thead>
            <Tr>
              <Th>{t('common.name')}</Th>
              <Th>{t('threshold.sensor')}</Th>
              <Th>{t('threshold.condition')}</Th>
              <Th>{t('virtual_switch.column_actions')}</Th>
              <Th>{t('outputs.actions')}</Th>
            </Tr>
          </Thead>
          <Tbody>
            {items.map((item, index) => (
              <Tr key={index}>
                <Td>
                  <div>{item.name || item.id}</div>
                  <div className="font-mono text-xs text-base-content/60">{item.id}</div>
                </Td>
                <Td className="font-mono text-xs">{item.sensor_id}</Td>
                <Td className="font-mono text-xs">{conditionText(item)}</Td>
                <Td>{actionBadges(item)}</Td>
                <Td>
                  <TableActions
                    onEdit={() => onEdit(index)}
                    onDelete={() => onDelete(index)}
                    editTitle={t('array_table_widget.edit_item')}
                    deleteTitle={t('array_table_widget.delete_item')}
                  />
                </Td>
              </Tr>
            ))}
          </Tbody>
        </Table>
      </div>
    </div>
  );
};

export default ThresholdTable;
