// Utility functions for config schema processing

import type { ConfigRecord, JsonSchema } from '../../../types/jsonSchema';

/**
 * A TimePeriod as the backend serialises it (any of the fields may be set).
 */
interface TimePeriodObject {
  hours?: number;
  minutes?: number;
  seconds?: number;
  milliseconds?: number;
  _total_in_seconds?: number;
}

/**
 * Bezpieczne sprawdzenie czy schemat jest obiektem JsonSchema i ma właściwość properties
 */
function hasProperties(schema: unknown): schema is JsonSchema {
  return !!schema && typeof schema === 'object' && 'properties' in schema;
}

/**
 * Bezpieczna konwersja schematu do JsonSchema
 */
function asExtendedSchema(schema: unknown): JsonSchema | undefined {
  if (!schema || typeof schema !== 'object') return undefined;
  return schema as JsonSchema;
}

 /**
   * Convert milliseconds back to string format for backend
   */
 export const convertMillisecondsToTimeperiod = (milliseconds: number): string => {
    // Check if it's a whole number of hours
    if (milliseconds >= 3600000 && milliseconds % 3600000 === 0) {
      return `${milliseconds / 3600000}h`;
    }
    // Check if it's a whole number of minutes
    else if (milliseconds >= 60000 && milliseconds % 60000 === 0) {
      return `${milliseconds / 60000}min`;
    }
    // Check if it's a whole number of seconds
    else if (milliseconds >= 1000 && milliseconds % 1000 === 0) {
      return `${milliseconds / 1000}s`;
    }
    // Otherwise use milliseconds
    else {
      return `${milliseconds}ms`;
    }
  };



  /**
   * Convert timeperiod object to milliseconds for form display
   */
  export const convertTimeperiodToMilliseconds = (timeperiodObj: unknown): number => {
    if (typeof timeperiodObj === 'number') return timeperiodObj;
    if (typeof timeperiodObj === 'string') {
      // Parse string like "120ms" or "30s"
      // Every unit the backend writes a TimePeriod with (see TimePeriod.__str__).
      const match = timeperiodObj.match(/^(\d+(?:\.\d+)?)(us|ms|s|min|m|h|d)?$/);
      if (match) {
        const value = parseFloat(match[1]);
        const unit = match[2] || 'ms';
        switch (unit) {
          case 'us': return value / 1000;
          case 'ms': return value;
          case 's': return value * 1000;
          case 'min':
          case 'm': return value * 60 * 1000;
          case 'h': return value * 60 * 60 * 1000;
          case 'd': return value * 24 * 60 * 60 * 1000;
          default: return value;
        }
      }
      return 0;
    }
    if (timeperiodObj && typeof timeperiodObj === 'object') {
      // Use milliseconds from timeperiod object
      const timeperiod = timeperiodObj as TimePeriodObject;
      // Number() is the same coercion `*` applies (undefined -> NaN -> falls through to 0)
      return timeperiod.milliseconds || Number(timeperiod._total_in_seconds) * 1000 || 0;
    }
    return 0;
  };

  /**
   * Convert form data back to original types based on original data and schema
   */
  export const convertFormDataToOriginalTypes = <T,>(formData: T, originalData: unknown, schema?: unknown): T =>
    convertFormDataValue(formData, originalData, schema) as T;

  const convertFormDataValue = (formData: unknown, originalData: unknown, schema?: unknown): unknown => {
    // Konwertujemy schema do ExtendedJSONSchema
    const extendedSchema = asExtendedSchema(schema);
    console.log("convertFormDataToOriginalTypes", formData, originalData, schema)
    
    // Handle arrays at top level - don't convert to object!
    if (Array.isArray(formData)) {
      const itemsSchema = extendedSchema?.items;
      return formData.map((item: unknown, index: number) => {
        if (typeof item === 'object' && item !== null) {
          const originalItem = Array.isArray(originalData) && index < originalData.length ? originalData[index] : {};
          
          // Convert timeperiod fields
          const convertedItem: ConfigRecord = { ...item };
          if (hasProperties(itemsSchema) && itemsSchema.properties) {
            Object.keys(convertedItem).forEach(itemKey => {
              const itemPropSchema = itemsSchema.properties?.[itemKey];
              const itemValue = convertedItem[itemKey];
              
              if (itemPropSchema && 
                  typeof itemPropSchema === 'object' && 
                  itemPropSchema['x-timeperiod'] === true && 
                  typeof itemValue === 'number') {
                convertedItem[itemKey] = convertMillisecondsToTimeperiod(itemValue);
              }
            });
          }
          
          // Recursively convert nested objects
          if (originalItem && typeof originalItem === 'object') {
            return convertFormDataValue(convertedItem, originalItem, itemsSchema);
          }
          
          return convertedItem;
        }
        return item;
      });
    }
    
    if (!originalData || typeof originalData !== 'object') return formData;
    if (!formData || typeof formData !== 'object') return formData;

    const original = originalData as ConfigRecord;
    const converted: ConfigRecord = { ...formData };
    
    // Przetwarzamy wszystkie klucze z formData, nie tylko z originalData
    // aby uwzględnić nowe pola dodane w formularzu
    Object.keys(converted).forEach(key => {
      const currentValue = converted[key];
      const originalValue = original[key];
      const propSchema = extendedSchema?.properties?.[key];
      
      // Jeśli klucz nie istnieje w originalData, zachowujemy wartość z formularza
      if (originalValue === undefined || originalValue === null) {
        return;
      }
      
      const originalType = typeof originalValue;
      
      // Handle array with items schema
      if (Array.isArray(currentValue)) {
        // Sprawdzamy czy schema ma definicję items
        if (propSchema && typeof propSchema === 'object' && propSchema.items) {
          converted[key] = currentValue.map((item: unknown, index: number) => {
            // Sprawdzamy czy element jest obiektem i czy mamy odpowiedni schemat
            if (typeof item === 'object' && item !== null && typeof propSchema.items === 'object') {
              const itemsSchema = propSchema.items;
              const originalItem = Array.isArray(originalValue) && index < originalValue.length ? originalValue[index] : {};
              
              // Konwertujemy pola timeperiod ZAWSZE (dla nowych i istniejących elementów)
              const convertedItem: ConfigRecord = { ...item };
              // Process all keys, not just those in schema (to catch TimePeriod objects)
              Object.keys(convertedItem).forEach(itemKey => {
                const itemPropSchema = hasProperties(itemsSchema) ? itemsSchema.properties?.[itemKey] : undefined;
                const val = convertedItem[itemKey];
                
                // Check if this is a timeperiod field (by schema or by detecting TimePeriod object)
                const isTimePeriodSchema = itemPropSchema && 
                    typeof itemPropSchema === 'object' && 
                    itemPropSchema['x-timeperiod'] === true;
                const isTimePeriodObject = typeof val === 'object' && val !== null &&
                    ('milliseconds' in val || 'seconds' in val || 
                     'minutes' in val || 'hours' in val || 
                     '_total_in_seconds' in val);
                
                if (isTimePeriodSchema || isTimePeriodObject) {
                  // If already string with unit (from SimpleTimePeriodInput), keep it
                  if (typeof val === 'string' && /^\d+(\.\d+)?\s*(ms|s|sec|min|h|hours?)$/i.test(val)) {
                    // Already has unit, keep as-is
                  }
                  // If number (milliseconds), convert to string with unit
                  else if (typeof val === 'number') {
                    convertedItem[itemKey] = convertMillisecondsToTimeperiod(val);
                  }
                  // If TimePeriod object from backend, convert to string
                  else if (isTimePeriodObject) {
                    const period = val as TimePeriodObject;
                    if (period.hours !== undefined && period.hours > 0) {
                      convertedItem[itemKey] = `${period.hours}h`;
                    } else if (period.minutes !== undefined && period.minutes > 0) {
                      convertedItem[itemKey] = `${period.minutes}min`;
                    } else if (period.seconds !== undefined && period.seconds > 0) {
                      convertedItem[itemKey] = `${period.seconds}s`;
                    } else if (period.milliseconds !== undefined && period.milliseconds > 0) {
                      convertedItem[itemKey] = `${period.milliseconds}ms`;
                    } else if (period._total_in_seconds !== undefined) {
                      convertedItem[itemKey] = convertMillisecondsToTimeperiod(period._total_in_seconds * 1000);
                    } else {
                      convertedItem[itemKey] = '0s';
                    }
                  }
                }
              });
              
              // Jeśli mamy oryginalny element, używamy rekurencji dla pozostałych pól
              if (originalItem && typeof originalItem === 'object') {
                return convertFormDataValue(convertedItem, originalItem, itemsSchema);
              }
              
              return convertedItem;
            }
            return item;
          });
        }
      }
      // Handle timeperiod fields - keep string values with units as-is
      // Also detect TimePeriod objects from backend even without schema
      else if ((propSchema && 
               typeof propSchema === 'object' && 
               propSchema['x-timeperiod'] === true) ||
               // Detect TimePeriod object by its structure
               (typeof currentValue === 'object' && currentValue !== null &&
                ('milliseconds' in currentValue || 'seconds' in currentValue || 
                 'minutes' in currentValue || 'hours' in currentValue || 
                 '_total_in_seconds' in currentValue))) {
        // If value is already a string with unit (e.g., "30s"), keep it
        if (typeof currentValue === 'string' && /^\d+(\.\d+)?\s*(ms|s|sec|min|h|hours?)$/i.test(currentValue)) {
          converted[key] = currentValue;
          console.log(`✓ Timeperiod ${key} already has unit: ${currentValue}`);
        }
        // If value is a number (milliseconds), convert to string with unit
        else if (typeof currentValue === 'number') {
          console.log(`Converting timeperiod ${key}: ${currentValue}ms`, propSchema);
          const timeperiodString = convertMillisecondsToTimeperiod(currentValue);
          converted[key] = timeperiodString;
        }
        // If value is a TimePeriod object from backend, convert to string
        else if (typeof currentValue === 'object' && currentValue !== null) {
          console.log(`Converting TimePeriod object ${key}:`, currentValue);
          const period = currentValue as TimePeriodObject;
          if (period.hours !== undefined && period.hours > 0) {
            converted[key] = `${period.hours}h`;
          } else if (period.minutes !== undefined && period.minutes > 0) {
            converted[key] = `${period.minutes}min`;
          } else if (period.seconds !== undefined && period.seconds > 0) {
            converted[key] = `${period.seconds}s`;
          } else if (period.milliseconds !== undefined && period.milliseconds > 0) {
            converted[key] = `${period.milliseconds}ms`;
          } else if (period._total_in_seconds !== undefined) {
            converted[key] = convertMillisecondsToTimeperiod(period._total_in_seconds * 1000);
          } else {
            converted[key] = '0s';
          }
        }
        // Otherwise keep as-is (shouldn't happen)
        else {
          converted[key] = currentValue;
        }
      }
      // Convert string back to number if original was number (but NOT for timeperiod fields)
      else if (originalType === 'number' && typeof currentValue === 'string') {
        const numValue = parseFloat(currentValue);
        if (!isNaN(numValue)) {
          converted[key] = numValue;
        }
      }
      // Handle nested objects recursively
      else if (typeof currentValue === 'object' && currentValue !== null && 
               typeof originalValue === 'object' && originalValue !== null) {
        converted[key] = convertFormDataValue(currentValue, originalValue, 
          propSchema && typeof propSchema === 'object' ? propSchema : undefined);
      }
    });
    
    return converted;
  };


/**
 * Drop the fields of one action that only repeat a default.
 *
 * @param actionItem - One action as the form holds it.
 * @returns The action without its default-valued fields, or null when nothing
 *   is left of it.
 */
const cleanAction = (actionItem: unknown): unknown => {
  if (typeof actionItem !== 'object' || actionItem === null) return actionItem;

  const action = actionItem as Record<string, unknown>;
  const cleanedAction: Record<string, unknown> = {};

  for (const [actionKey, actionValue] of Object.entries(action)) {
    // Skip default values for action fields
    if (actionKey === 'action_cover' && actionValue === 'TOGGLE') continue;
    if (actionKey === 'action_output' && actionValue === 'TOGGLE') continue;
    if (actionKey === 'transition' && (actionValue === 0 || actionValue === 0.0)) continue;
    if (actionKey === 'data' && typeof actionValue === 'object' && Object.keys(actionValue as object).length === 0) continue;
    if (actionKey === 'repeat' && !actionValue) continue;
    if (actionKey === 'repeat_interval' && !action.repeat) continue;
    if (actionKey === 'colors' && action.action_output !== 'CYCLE_COLOR') continue;
    if (actionKey === 'presets' && action.action_output !== 'CYCLE_PRESET') continue;

    cleanedAction[actionKey] = actionValue;
  }

  return Object.keys(cleanedAction).length > 0 ? cleanedAction : null;
};

/**
 * Clean every action in a list, dropping the ones nothing is left of.
 *
 * @param actionList - Actions in the order they run.
 * @returns The cleaned list, order kept.
 */
const cleanActionList = (actionList: unknown[]): unknown[] =>
  actionList.map(cleanAction).filter((item) => item !== null);

  /**
 * Usuwa z formData:
 * 1. Pola ukryte (ui:widget: "hidden" w uiSchema)
 * 2. Pola o wartości domyślnej (zdefiniowanej w schema)
 *
 * @param formData - Dane formularza przekazywane przez RJSF
 * @param schema - JSON Schema sekcji
 * @param uiSchema - uiSchema sekcji
 * @returns Nowy obiekt bez ukrytych pól i pól z wartością domyślną
 */
export const stripHiddenAndDefaults = <T,>(
    formData: T,
    schema: unknown,
    uiSchema: unknown = {}
  ): T => stripHiddenAndDefaultsValue(formData, schema, uiSchema) as T;

const stripHiddenAndDefaultsValue = (
    formData: unknown,
    schemaInput: unknown,
    uiSchemaInput: unknown
  ): unknown => {
    // Same property reads as before; the casts only name the shapes.
    const schema = schemaInput as JsonSchema | null | undefined;
    const uiSchema = uiSchemaInput as ConfigRecord | null | undefined;
    
    // Handle arrays
    if (Array.isArray(formData)) {
      const filteredArray = formData
        .map((item: unknown) => {
          // For arrays, uiSchema might be structured differently
          const itemUiSchema = uiSchema?.items || uiSchema || {};
          return stripHiddenAndDefaultsValue(item, schema?.items, itemUiSchema);
        })
        .filter((item) => {
          // Keep item if it's not undefined and not an empty object
          if (item === undefined || item === null) return false;
          if (typeof item !== "object") return true;
          if (Array.isArray(item)) return item.length > 0;
          return Object.keys(item).length > 0;
        });
      
      return filteredArray;
    }
    
    // Handle primitives
    if (typeof formData !== "object" || formData === null) {
      return formData;
    }
    
    const record = formData as ConfigRecord;
    const result: ConfigRecord = {};
    
    for (const key of Object.keys(record)) {
      const fieldValue = record[key];
      const fieldSchema = schema?.properties?.[key];
      const fieldUiSchema = (uiSchema?.[key] || {}) as ConfigRecord;
      
      // Skip hidden fields
      if (fieldUiSchema["ui:widget"] === "hidden") {
        console.log(`Skipping hidden field: ${key}`);
        continue;
      }
      
      // Special handling for actions. Two shapes reach here: inputs keep them
      // per click type (`{single: [...], double: [...]}`), a schedule keeps a
      // plain list. The list used to go through the dict branch, where
      // Object.entries yields ["0", action] pairs whose value is not an array —
      // so every action was skipped and the whole field dropped, and the
      // backend then refused the schedule for having no actions.
      if (key === 'actions' && Array.isArray(fieldValue)) {
        const cleanedList = cleanActionList(fieldValue);
        if (cleanedList.length > 0) {
          result[key] = cleanedList;
        }
        continue;
      }
      if (key === 'actions' && typeof fieldValue === 'object' && fieldValue !== null) {
        const cleanedActions: ConfigRecord = {};

        for (const [actionType, actionList] of Object.entries(fieldValue)) {
          if (Array.isArray(actionList)) {
            const cleanedList = cleanActionList(actionList);
            if (cleanedList.length > 0) {
              cleanedActions[actionType] = cleanedList;
            }
          }
        }

        if (Object.keys(cleanedActions).length > 0) {
          result[key] = cleanedActions;
        }
        continue;
      }
      
      // Skip empty data objects
      if (key === 'data' && typeof fieldValue === 'object' && fieldValue !== null && Object.keys(fieldValue).length === 0) {
        continue;
      }
      
      // Skip fields with default values
      const defaultValue = fieldSchema?.default;
      if (defaultValue !== undefined) {
        // Special handling for timeperiod fields (x-timeperiod: true)
        if (fieldSchema?.['x-timeperiod'] === true) {
          // Convert both to milliseconds for comparison
          const defaultMs = convertTimeperiodToMilliseconds(defaultValue);
          const fieldMs = convertTimeperiodToMilliseconds(fieldValue);
          if (defaultMs === fieldMs) {
            continue;
          }
        } else if (JSON.stringify(fieldValue) === JSON.stringify(defaultValue)) {
          continue;
        }
      }
      
      // Recursively process nested objects and arrays
      const processedChild = stripHiddenAndDefaultsValue(fieldValue, fieldSchema, fieldUiSchema);
      
      // Include field if it has meaningful content
      if (processedChild !== undefined && processedChild !== null && processedChild !== '') {
        if (typeof processedChild === "object") {
          if (Array.isArray(processedChild)) {
            if (processedChild.length > 0) {
              result[key] = processedChild;
            }
          } else {
            if (Object.keys(processedChild).length > 0) {
              result[key] = processedChild;
            }
          }
        } else {
          result[key] = processedChild;
        }
      }
    }
    
    return result;
  }
/**
 * Remove the keys of a list item that are for display only: those starting
 * with '_' (a CAN slave's live outputs, a remote input's device name). They
 * never go to the file. `_type` stays: composite sections split by it.
 */
export const dropDisplayOnlyKeys = (item: Record<string, unknown>): void => {
  for (const key of Object.keys(item)) {
    if (key.startsWith('_') && key !== '_type') delete item[key];
  }
};

/** Equal for the same data, whatever the order of its keys and what is only for display. */
const comparable = (data: unknown): string =>
  JSON.stringify(data, (key, value) => {
    if (key.startsWith('_') && key !== '_type') return undefined;
    if (!value || typeof value !== 'object' || Array.isArray(value)) return value;
    return Object.fromEntries(Object.entries(value).sort(([a], [b]) => (a < b ? -1 : 1)));
  });

/** Whether both hold the same, whatever the order of keys and what is only for display. */
export const sameData = (a: unknown, b: unknown): boolean => comparable(a) === comparable(b);

/**
 * The entries at the end of the list `now` that `before` does not have, when
 * everything else in it is as it was; null when anything else changed.
 */
export const addedEntries = (before: unknown, now: unknown): Record<string, unknown>[] | null => {
  if (!Array.isArray(now)) return null;
  const held = Array.isArray(before) ? before : [];
  return comparable(now.slice(0, held.length)) === comparable(held) ? now.slice(held.length) : null;
};
