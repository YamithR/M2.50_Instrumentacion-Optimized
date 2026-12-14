// M2.50 DAQ — aplicación de escritorio (Tauri 2).
// En release no abre consola de Windows.
#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

mod ble;
mod calibration;
#[cfg(test)]
mod golden;
mod commands;
mod protocol;
mod sim;
mod usb;

fn main() {
    tauri::Builder::default()
        .manage(commands::AppState::default())
        .setup(|app| {
            commands::init(app.handle())?;
            Ok(())
        })
        .invoke_handler(tauri::generate_handler![
            commands::app_info,
            commands::open_link,
            commands::ports,
            commands::set_c3_style,
            commands::get_c3_style,
            commands::connect_usb,
            commands::connect_ble,
            commands::disconnect,
            commands::start_sim,
            commands::stop_sim,
            commands::cal_action,
            commands::cal_model,
            commands::set_cpr,
            commands::pulse,
            commands::sensor_override,
            commands::encoder_delta,
            commands::sim_control,
        ])
        .build(tauri::generate_context!())
        .expect("error al iniciar M2.50 DAQ")
        .run(|app, event| {
            if let tauri::RunEvent::Exit = event {
                commands::shutdown(app);
            }
        });
}
