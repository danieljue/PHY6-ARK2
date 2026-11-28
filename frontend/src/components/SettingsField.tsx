import type { Dispatch, SetStateAction } from 'react';

import InputConfig from './InputConfig';
import ToggleConfig from './ToggleConfig';

interface SettingsFieldBase {
  /** What the operator sees above the control. */
  label: string;
  /** Dotted config path sent to the API, e.g. `subscriptions.channel_size`. */
  name: string;
  onUpdate: (name: string, value: string | boolean | number | null) => void | Promise<void>;
}

interface NumberField extends SettingsFieldBase {
  type: 'number';
  /** Draft value held by the page. */
  value: number | null;
  /** Value as loaded from the server, so the control can offer Update / Cancel. */
  oldValue?: number | null;
  setValue: Dispatch<SetStateAction<number | null>>;
}

interface TextField extends SettingsFieldBase {
  type: 'text';
  value: string | null;
  oldValue?: string | null;
  setValue: Dispatch<SetStateAction<string | null>>;
}

interface ToggleField extends SettingsFieldBase {
  type: 'toggle';
  value: boolean;
  oldValue?: never;
  setValue?: never;
}

export type SettingsFieldProps = NumberField | TextField | ToggleField;

/**
 * One row of a settings group: a label plus the control that writes it.
 *
 * Settings pages are long and flat, so the row wrapper, the label and the choice
 * between a text input and a toggle live here once. A section is then a table of
 * field descriptors rendered through this component, which is why adding a
 * setting is one descriptor row instead of another block of JSX.
 *
 * The props are a discriminated union on `type`, so a number field cannot be
 * handed a string setter.
 */
const SettingsField = (props: SettingsFieldProps) => {
  return (
    <div className="settings-box-wrapper">
      <div>
        <p>{props.label}</p>
      </div>
      {props.type === 'toggle' ? (
        <ToggleConfig name={props.name} value={props.value} updateCallback={props.onUpdate} />
      ) : (
        <InputConfig
          type={props.type}
          name={props.name}
          value={props.value}
          setValue={props.setValue}
          oldValue={props.oldValue ?? null}
          updateCallback={props.onUpdate}
        />
      )}
    </div>
  );
};

export default SettingsField;
